"""Shared fakes and helpers of the framing tests (split from test_framing.py)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Optional

from embodiment.contract import ContextPacket, ModelResponse, Task, ToolCall
from embodiment.framing import Framing
from embodiment.loop import (
    DECISION_DENY,
    DECISION_REWRITE,
    EVENT_PRE_TOOL,
    HookDecision,
    ToolOutcome,
    run,
)
from embodiment.presence_engine import PresenceEngine, PresenceIO

_FRAMING_SRC = Path(__file__).resolve().parents[1] / "embodiment" / "framing.py"


#: The reference identity. It lives HERE, in a test, and never in the module —
#: identity is configuration, never inference (design rule 2).
_IDENTITY = "Gwen"


_BASE = "You are an agent. Read the file, change one line, then finish."


_SUB_BASE = "Summarise the file you are handed. Return the summary and nothing else."


#: Every base a framer must hand straight back when nothing is configured.
_BASES = (
    None,
    "",
    "a",
    _BASE,
    "line one\nline two\n\nline four",
    "  leading and trailing  ",
    "unicode: héllo — ✓ 世界",
    "x" * 5000,
    "{not} a {format} template",
)


# ── doubles ───────────────────────────────────────────────────────────────────


def _task(**kw: Any) -> Task:
    fields: dict[str, Any] = {"id": "t1", "repo_path": "/repo", "instruction": "do the thing"}
    fields.update(kw)
    return Task(**fields)


def _call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"c-{name}", name=name, arguments=dict(arguments))


class Recorder:
    """A ``complete`` seam replaying scripted turns and recording each transcript."""

    def __init__(self, *responses: ModelResponse) -> None:
        self.responses = list(responses)
        self.transcripts: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.transcripts.append([dict(m) for m in messages])
        return self.responses[min(len(self.transcripts) - 1, len(self.responses) - 1)]

    @property
    def first_system(self) -> str:
        return str(self.transcripts[0][0]["content"])


class RoutingExecutor:
    """Records every routed call so two drives can be compared call for call."""

    def __init__(self) -> None:
        self.routed: list[tuple[str, dict[str, Any]]] = []

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.routed.append((name, dict(arguments)))
        if name == "finish":
            return ToolOutcome(result="done", finished=True, finish_summary="all done")
        return ToolOutcome(result=f"ran {name}")


class SpawningExecutor(RoutingExecutor):
    """A host executor that composes a *subagent* prompt when the loop delegates.

    This is the shape the acceptance criterion is really about: the top-level
    drive carries cortex framing, and the typed subagent the host spawns inside
    its own executor composes its prompt through the subagent role instead.
    """

    def __init__(self, framing: Framing) -> None:
        super().__init__()
        self.framing = framing
        self.subagent_prompts: list[Optional[str]] = []

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name == "spawn":
            self.subagent_prompts.append(self.framing.subagent(_SUB_BASE))
        return super().execute(name, arguments)


class RecordingHooks:
    """Fires a ``deny`` and a ``rewrite`` so approval decisions are observable."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, Optional[str], dict[str, Any]]] = []

    def __call__(self, event: Any) -> Optional[HookDecision]:
        self.seen.append((event.event, event.tool, dict(event.arguments or {})))
        if event.event != EVENT_PRE_TOOL:
            return None
        if event.tool == "blocked":
            return HookDecision(decision=DECISION_DENY, reason="policy", source="test")
        if event.tool == "read_file":
            return HookDecision(
                decision=DECISION_REWRITE,
                arguments={"path": "safe.txt"},
                source="test",
            )
        return None


def _drive(system_prompt: Optional[str]) -> tuple[Recorder, RoutingExecutor, RecordingHooks, Any]:
    """One full loop drive: a denied tool, a rewritten tool, then a finish."""
    complete = Recorder(
        ModelResponse(content="", tool_calls=[_call("blocked", path="secret.txt")]),
        ModelResponse(content="", tool_calls=[_call("read_file", path="raw.txt")]),
        ModelResponse(content="", tool_calls=[_call("finish")]),
    )
    executor = RoutingExecutor()
    hooks = RecordingHooks()
    outcome = run(
        complete,
        _task(),
        executor=executor,
        max_steps=6,
        system_prompt=system_prompt,
        hooks=hooks,
    )
    return complete, executor, hooks, outcome


#: The only fields two identical drives may legitimately differ on: the loop
#: reads a real clock, so wall-time is noise, not a framing difference.
_CLOCK_FIELDS = ("started_at", "duration_seconds")


def _timeless(result: dict[str, Any]) -> dict[str, Any]:
    """A result dict with the clock-derived fields removed, and only those."""
    stats = dict(result.get("stats") or {})
    for key in _CLOCK_FIELDS:
        assert key in stats, f"{key} is no longer where this normalization expects it"
        stats.pop(key)
    return {**result, "stats": stats}


def _presence_lines(**kw: Any) -> list[str]:
    """Every line a REAL :class:`PresenceEngine` renders for one acknowledgment."""
    lines: list[str] = []
    engine = PresenceEngine(io=PresenceIO(render=lines.append), **kw)
    engine.acknowledge(ContextPacket(original="fix the bug", ack="on it"))
    return lines


# ── AST helpers ───────────────────────────────────────────────────────────────


def _module_ast() -> ast.Module:
    return ast.parse(_FRAMING_SRC.read_text(encoding="utf-8"))


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    """Every function in the module, nested ones included, by name."""
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _docstring_nodes(tree: ast.Module) -> set[int]:
    """``id()`` of every docstring constant — module, class and function alike."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", [])
        if not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            if isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def _body_without_docstring(node: ast.FunctionDef) -> list[ast.stmt]:
    body = list(node.body)
    first = body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        if isinstance(first.value.value, str):
            return body[1:]
    return body


def _identifiers(tree: ast.AST) -> set[str]:
    """Every identifier the CODE uses — names, attributes, arguments, keywords."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
    return names


# ── 5. no second mind, and never a senses lobe ────────────────────────────────


#: Vocabulary a museless composition may not use: it would claim a mind that a
#: single-model run does not have.
_SECOND_MIND = (
    r"\bmuse\b",
    r"\badvic\w*",
    r"\badvis\w*",
    r"\blane\b",
    r"\bparallel\b",
    r"\bbeside\b",
    r"\bsecond mind\b",
    r"\banother mind\b",
    r"\bother mind\b",
    r"\bpropos\w*",
    r"\bdeepthink\b",
)


#: Vocabulary NO composition may use. embodiment ships one actor loop; the
#: senses coordination loop stays in colleague (confirmed claim ``c30``).
_SENSES = (
    r"\bsenses\b",
    r"\bsense\b",
    r"\bperceiv\w*",
    r"\bperception\b",
    r"\bspeak-?back\b",
    r"\bspeakback\b",
    r"\bintake\b",
    r"\btranscri\w*",
    r"\blobe\b",
    r"\bthird mind\b",
)


def _mentions(text: str, patterns: tuple[str, ...]) -> list[str]:
    return [p for p in patterns if re.search(p, text, re.IGNORECASE)]
