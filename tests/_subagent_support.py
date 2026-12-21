"""Shared fakes and helpers of the subagent tests (split from test_subagent.py)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Optional

from embodiment.contract import OK, ContextPacket, ModelResponse, SubResult, Task, ToolCall
from embodiment.loop import (
    DECISION_ALLOW,
    DECISION_REWRITE,
    HookDecision,
    LoopControls,
    ToolOutcome,
    UnknownToolError,
    run,
)
from embodiment.subagent import (
    NO_SPAWNS,
    SpawnRequest,
    SubagentCall,
    SubagentResult,
    as_count,
    attenuate,
)
from tests._loop_sources import LoopSources
from tests._package_sources import PackageSources

_REPO_ROOT = Path(__file__).resolve().parents[1]


_SEAM_SRC = PackageSources("subagent")


_LOOP_SRC = LoopSources()


_GOLDEN_PATH = _REPO_ROOT / "tests" / "goldens" / "spawn_free_drive.json"


_PACKAGE = _REPO_ROOT / "embodiment"


# ── doubles ───────────────────────────────────────────────────────────────────


def _task(**kw: Any) -> Task:
    fields = {"id": "t1", "repo_path": "/repo", "instruction": "do the thing"}
    fields.update(kw)
    return Task(**fields)


def _call(name: str = "delegate", cid: str = "c1", **arguments: Any) -> ToolCall:
    return ToolCall(id=cid, name=name, arguments=dict(arguments))


def _turn(*calls: ToolCall, content: str = "", **kw: Any) -> ModelResponse:
    return ModelResponse(content=content, tool_calls=list(calls), **kw)


class Scripted:
    """A ``complete`` seam replaying fixed turns, then repeating the last."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.calls.append([dict(m) for m in messages])
        item = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    @property
    def turns(self) -> int:
        return len(self.calls)


class ChildExecutor:
    """A deliberately NARROWER tool surface than its parent: no ``delegate``."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.seen.append(name)
        if name == "finish":
            return ToolOutcome(result="done", finished=True, finish_summary="child done")
        if name == "read_note":
            return ToolOutcome(result="a note")
        raise UnknownToolError(f"unknown tool: {name}")


class DelegatingExecutor:
    """A parent tool surface whose ``delegate`` verb asks the loop for a child."""

    def __init__(self, **request_kw: Any) -> None:
        self.request_kw = request_kw
        self.requests: list[SpawnRequest] = []
        self.children: list[ChildExecutor] = []
        self.seen: list[str] = []

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.seen.append(name)
        if name == "finish":
            return ToolOutcome(result="done", finished=True, finish_summary="parent done")
        if name != "delegate":
            return ToolOutcome(result=f"{name} ok")
        child_executor = ChildExecutor()
        self.children.append(child_executor)
        request = SpawnRequest(
            task=Task(
                id=f"child-{len(self.requests) + 1}",
                repo_path="/repo",
                instruction=arguments.get("instruction", "the sub-task"),
            ),
            executor=child_executor,
            **self.request_kw,
        )
        self.requests.append(request)
        return ToolOutcome(result="delegating", spawn=request)


class RecordingSeam:
    """A ``SubagentFn`` that records the calls it got and replies from a script."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[SubagentCall] = []

    def __call__(self, call: SubagentCall) -> Any:
        self.calls.append(call)
        item = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(call)
        return item


def _sub(task_id: str = "child-1", **kw: Any) -> SubResult:
    fields: dict[str, Any] = {
        "task_id": task_id,
        "engine": "mock",
        "model": "m",
        "status": OK,
        "summary": "the child's answer",
    }
    fields.update(kw)
    return SubResult(**fields)


def _drive(*responses: Any, **kw: Any) -> Any:
    kw.setdefault("executor", DelegatingExecutor())
    kw.setdefault("max_steps", 8)
    task = kw.pop("task", None) or _task()
    return run(Scripted(*responses), task, **kw)


def _simulate(allowance: int) -> tuple[int, int]:
    """Descendants and depth of a maximally greedy tree, under the mint rule.

    Mirrors ``_delegate`` exactly: while the allowance is positive, mint a child
    at ``attenuate(allowance)`` and decrement the parent by the same function.
    """
    remaining = as_count(allowance)
    descendants = 0
    depth = 0
    while remaining > NO_SPAWNS:
        child = attenuate(remaining)
        remaining = attenuate(remaining)
        sub_descendants, sub_depth = _simulate(child)
        descendants += 1 + sub_descendants
        depth = max(depth, 1 + sub_depth)
    return descendants, depth


# ── 3. the structural proof (AST) ─────────────────────────────────────────────


def _tree(path: Path | PackageSources) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _function(tree: ast.AST, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _calls_named(node: ast.AST, name: str) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(node)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
    ]


# ── 4. budgets compose ────────────────────────────────────────────────────────


class _Rig:
    """A recursive host: its ``SubagentFn`` drives a child through the real loop.

    One shared counter counts EVERY completion anywhere in the tree, which is
    what makes "the parent's ``max_steps`` bounds total turns including
    children" a measured statement rather than an assertion about intent.
    """

    def __init__(self, *, child_turns: int = 1, greedy: bool = False) -> None:
        self.child_turns = child_turns
        self.greedy = greedy
        self.completions = 0
        self.drives: list[tuple[str, int, int]] = []  # (task id, allowance, depth)
        self.max_depth = 0

    # -- the child's own model seam ------------------------------------------
    def _complete(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.completions += 1
        last = messages[-1]
        content = last.get("content")
        text = content if isinstance(content, str) else ""
        if self.greedy and "refused-allowance" not in text:
            return _turn(_call("delegate", cid=f"c{self.completions}"))
        if len([m for m in messages if m.get("role") == "tool"]) >= self.child_turns:
            return _turn(_call("finish", cid=f"c{self.completions}"))
        return _turn(_call("read_note", cid=f"c{self.completions}"))

    # -- the injected seam ---------------------------------------------------
    def __call__(self, call: SubagentCall) -> SubagentResult:
        self.drives.append((call.task.id, call.allowance, call.depth))
        self.max_depth = max(self.max_depth, call.depth)
        executor = DelegatingExecutor() if self.greedy else call.executor
        outcome = run(
            self._complete,
            call.task,
            executor=executor,
            max_steps=call.max_steps,
            subagent=self,
            spawn_allowance=call.allowance,
            lineage=call.lineage,
            controls=LoopControls(synthesis=False, incompletion=False, write_intent=False),
        )
        return SubagentResult(
            sub_result=_sub(
                task_id=call.task.id,
                summary=outcome.result.summary,
                status=outcome.result.status,
            ),
            model_turns=outcome.result.stats.model_turns + outcome.child_model_turns,
            degradations=list(outcome.degradations),
            exit_reason=outcome.exit_reason,
        )


# ── 9. the spawn-free path is byte-identical to today ─────────────────────────


class _GoldenExecutor:
    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.changed: set[str] = set()
        self.bytes_written = 11

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.seen.append((name, dict(arguments)))
        if name == "read_file":
            return ToolOutcome(result="file contents")
        if name == "write_file":
            self.changed.add("a.py")
            return ToolOutcome(result="wrote 11 bytes", changed_file="a.py")
        if name == "finish":
            return ToolOutcome(result="done", finished=True, finish_summary="")
        raise UnknownToolError(f"unknown tool: {name}")


class _GoldenHooks:
    def __call__(self, event: Any) -> Any:
        if event.event == "pre_tool" and event.tool == "write_file":
            return [HookDecision(decision=DECISION_REWRITE, arguments={"path": "a.py"}, source="h")]
        return [HookDecision(decision=DECISION_ALLOW, source="h")]


class _GoldenProgress:
    def __init__(self) -> None:
        self.seen: list[tuple[int, str, str, bool]] = []
        self.raised = False

    def __call__(self, index: int, tool: str, arguments: Any, ok: bool) -> None:
        if not self.raised:
            self.raised = True
            raise RuntimeError("sink cold")
        self.seen.append((index, tool, repr(arguments), ok))


class _GoldenSink:
    def __init__(self) -> None:
        self.seen: list[str] = []

    @property
    def active(self) -> bool:
        return True

    def acknowledge(self, packet: Optional[ContextPacket]) -> Any:
        self.seen.append(f"ack:{packet.original if packet else ''}")
        return []

    def on_operator_message(self, text: str) -> Any:
        self.seen.append(f"op:{text}")
        return []

    def on_progress_boundary(self, *, step_count: int = 0, phase_changed: bool = False) -> Any:
        self.seen.append(f"beat:{step_count}:{phase_changed}")
        return []


class _GoldenInbox:
    def __init__(self) -> None:
        self.polls = 0

    def __call__(self) -> Optional[list[str]]:
        self.polls += 1
        return ["are you there?"] if self.polls == 1 else None
