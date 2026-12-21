"""Shared fakes and helpers of the loop tests (split from test_loop.py)."""

from __future__ import annotations

import ast
from typing import Any, Optional

from embodiment.contract import OK, ContextPacket, ModelResponse, Task, TaskResult, ToolCall
from embodiment.loop import LoopControls, ToolOutcome, UnknownToolError, run
from tests._loop_sources import LoopSources

_LOOP_SRC = LoopSources()


# ── fixtures / doubles ────────────────────────────────────────────────────────


def _task(**kw: Any) -> Task:
    fields = {"id": "t1", "repo_path": "/repo", "instruction": "do the thing"}
    fields.update(kw)
    return Task(**fields)


def _call(name: str = "read_file", **arguments: Any) -> ToolCall:
    return ToolCall(id=f"c{name}", name=name, arguments=dict(arguments))


def _turn(*calls: ToolCall, content: str = "", **kw: Any) -> ModelResponse:
    return ModelResponse(content=content, tool_calls=list(calls), **kw)


class Scripted:
    """A ``complete`` seam replaying a fixed list of turns (then repeating the last).

    Records every message list it was handed so a test can assert what the loop
    put on the wire.
    """

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.calls.append([dict(m) for m in messages])
        item = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(messages)
        return item

    @property
    def turns(self) -> int:
        return len(self.calls)


class FakeExecutor:
    """The minimum an executor must be: one ``execute`` method.

    Optional ledger attributes (``changed`` / ``bytes_written`` / ``sub_results``)
    are opt-in — :class:`MinimalExecutor` below proves the loop drives without them.
    """

    def __init__(self, **outcomes: ToolOutcome) -> None:
        self.outcomes = outcomes
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.changed: set[str] = set()
        self.bytes_written = 0

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.seen.append((name, dict(arguments)))
        if name not in self.outcomes:
            raise UnknownToolError(f"unknown tool: {name}")
        outcome = self.outcomes[name]
        if outcome.changed_file:
            self.changed.add(outcome.changed_file)
        return outcome


class MinimalExecutor:
    """Only ``execute`` — no ledger attributes at all."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.seen.append((name, dict(arguments)))
        if name == "finish":
            return ToolOutcome(result="done", finished=True, finish_summary="all done")
        return ToolOutcome(result="ok")


def _reading_executor(**extra: ToolOutcome) -> FakeExecutor:
    outcomes = {
        "read_file": ToolOutcome(result="file contents"),
        "write_file": ToolOutcome(result="wrote", changed_file="a.py"),
        "finish": ToolOutcome(result="done", finished=True, finish_summary="all done"),
    }
    outcomes.update(extra)
    return FakeExecutor(**outcomes)


class RecordingHooks:
    """An injected hook runner that records every event and replies from a script."""

    def __init__(self, **by_event: Any) -> None:
        self.by_event = by_event
        self.events: list[tuple[str, Optional[str], Optional[dict[str, Any]]]] = []

    def __call__(self, event: Any) -> Any:
        self.events.append((event.event, event.tool, event.arguments))
        reply = self.by_event.get(event.event)
        if callable(reply):
            return reply(event)
        return reply

    def names(self) -> list[str]:
        return [e[0] for e in self.events]


class FakeSink:
    """A :class:`PresenceSink` stand-in recording every beat the loop drives."""

    def __init__(self, *, active: bool = True, raises: bool = False) -> None:
        self._active = active
        self._raises = raises
        self.acknowledged: list[Optional[ContextPacket]] = []
        self.boundaries: list[tuple[int, bool]] = []
        self.operator: list[str] = []

    @property
    def active(self) -> bool:
        return self._active

    def acknowledge(self, packet: Optional[ContextPacket]) -> list[Any]:
        if self._raises:
            raise RuntimeError("sink exploded")
        self.acknowledged.append(packet)
        return []

    def on_operator_message(self, text: str) -> list[Any]:
        if self._raises:
            raise RuntimeError("sink exploded")
        self.operator.append(text)
        return []

    def on_progress_boundary(self, *, step_count: int = 0, phase_changed: bool = False):
        if self._raises:
            raise RuntimeError("sink exploded")
        self.boundaries.append((step_count, phase_changed))
        return []


def _drive(*responses: Any, **kw: Any):
    """Run the loop over ``responses`` with sane defaults; return the outcome."""
    kw.setdefault("executor", _reading_executor())
    kw.setdefault("max_steps", 10)
    task = kw.pop("task", None) or _task()
    return run(Scripted(*responses), task, **kw)


def _work_ctx() -> Any:
    """A minimal ``_Work`` context, for unit-testing a ``ctx``-taking helper
    without driving a whole loop through :func:`run`."""
    from embodiment.loop import _Work

    task = _task()
    return _Work(
        complete=lambda messages: _turn(_call("finish")),
        executor=_reading_executor(),
        task=task,
        result=TaskResult(task_id=task.id, status=OK),
        messages=[],
        controls=LoopControls(),
    )


# ── 1. injection only ─────────────────────────────────────────────────────────


def _imported_modules() -> set[str]:
    tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


# ── 2. termination ────────────────────────────────────────────────────────────


def _exit_returning_functions() -> set[str]:
    """Every function in ``loop.py`` that returns an ``EXIT_*`` constant.

    Counts a constant appearing ANYWHERE in the returned expression, not only a
    bare ``return EXIT_X``: ``_advance_turn`` returns it inside a tuple, and a
    new exit smuggled in as one element of some other shape would otherwise
    slip past this read entirely.
    """
    tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
    producers: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Return) or inner.value is None:
                continue
            for name in ast.walk(inner.value):
                if isinstance(name, ast.Name) and name.id.startswith("EXIT_"):
                    producers.add(node.name)
    return producers


def _work_loop_node() -> ast.FunctionDef:
    tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_work_loop":
            return node
    raise AssertionError("_work_loop not found")


def _comparable(outcome: Any) -> dict[str, Any]:
    """A result dict with the wall-clock fields blanked, for equality assertions."""
    data = outcome.result.to_dict()
    stats = dict(data["stats"])
    stats["started_at"] = ""
    stats["duration_seconds"] = 0.0
    data["stats"] = stats
    return data


def _boom_sink(*args: Any) -> None:
    raise RuntimeError("sink down")


def _never_finishes(_messages):
    return _turn(_call("noop"))
