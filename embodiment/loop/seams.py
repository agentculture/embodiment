"""The loop's tool, hook and observability seams (moved unchanged from `loop`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence, Union, runtime_checkable

from embodiment.contract import ModelResponse, Task
from embodiment.loop.constants import _DECISIVE
from embodiment.subagent import SpawnRequest

# ── the tool seam ─────────────────────────────────────────────────────────────


class ToolError(Exception):
    """A tool call the host's executor cannot honor (bad path, missing file, …).

    Costs exactly one non-ok step with a self-correcting message fed back to the
    model — never the run. Hosts raise it from :meth:`ToolExecutor.execute`.
    """


class UnknownToolError(ToolError):
    """A call naming a tool the host does not have.

    Distinguished from a plain :class:`ToolError` so a host can tell a broken
    tool-call *protocol* from an ordinary bad call to a real tool. The loop
    itself treats both identically — one self-correcting step — because a
    special exit for a broken channel would be a fourth way out of the loop.
    """


@dataclass
class ToolOutcome:
    """The result of executing one tool call.

    ``finished`` is how a host signals the model's finish: the loop reads it,
    never a tool *name*, so a host is free to call its terminal tool anything.
    """

    result: str
    changed_file: Optional[str] = None
    finished: bool = False
    finish_summary: str = ""
    destination: Optional[str] = None
    """A goal-frame slug the work item aimed at, when the host tracks one."""
    announcement: Optional[str] = None
    """The arrival announcement declared on finish, when the host tracks one."""
    media_part: Optional[dict[str, Any]] = None
    """An OpenAI content part produced by a media-viewing tool. The tool message
    itself stays a plain string (the wire-safe convention); a non-``None`` part
    rides a follow-up user parts message the next turn sees."""
    spawn: Optional[SpawnRequest] = None
    """A request to delegate this call's work to a child drive, or ``None`` for
    an ordinary tool. The host's executor decides *when* to delegate (it owns
    tool naming); the loop decides *how far the child reaches* and charges what
    it spends. ``None`` — the default — leaves the drive byte-identical to one
    with no subagent seam at all: nothing is called, nothing is recorded."""


@runtime_checkable
class ToolExecutor(Protocol):
    """The structural shape of the injected tool surface — one required method.

    The loop never constructs an executor and never enumerates tools: what the
    model may do is entirely the host's to decide, which is what keeps
    ``embodiment`` free of any shell or filesystem coupling (constraint C6).

    Three OPTIONAL ledger attributes are read defensively when present, because
    a minimal stand-in with nothing but ``execute`` must drive a whole run:

    * ``changed`` — an iterable of paths the run wrote (→ ``changed_files``);
    * ``bytes_written`` — an int (→ ``stats.bytes_written``);
    * ``sub_results`` — a list of :class:`~embodiment.contract.SubResult`.
    """

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome: ...


# ── the hook seam ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class HookEvent:
    """What the loop hands the injected hook runner at one lifecycle event."""

    event: str
    task: Task
    tool: Optional[str] = None
    arguments: Optional[dict[str, Any]] = None
    step_index: int = 0

    def payload(self) -> dict[str, Any]:
        """A JSON-ready payload, for a host that relays hooks to another process."""
        return {
            "event": self.event,
            "tool": self.tool,
            "arguments": self.arguments,
            "task_id": self.task.id,
            "repo_path": self.task.repo_path,
            "step_index": self.step_index,
        }


@dataclass(frozen=True)
class HookDecision:
    """One hook's verdict.

    Only ``deny`` and ``rewrite`` are control-bearing, and only on ``pre_tool``.
    ``source`` labels which hook spoke — a command, a plugin name, whatever the
    host's hook system calls things; the loop only records it.
    """

    decision: str
    arguments: Optional[dict[str, Any]] = None
    reason: str = ""
    exit_code: Optional[int] = None
    source: str = ""

    @property
    def control_bearing(self) -> bool:
        return self.decision in _DECISIVE


@dataclass(frozen=True)
class HookFiring:
    """The record of one hook having run, appended in order.

    The contract module deliberately does not carry this shape: the hook
    lifecycle belongs to the loop, so its record does too.
    """

    event: str
    tool: Optional[str]
    source: str
    decision: str
    exit_code: Optional[int] = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "tool": self.tool,
            "source": self.source,
            "decision": self.decision,
            "exit_code": self.exit_code,
            "reason": self.reason,
        }


#: The injected hook runner: given one :class:`HookEvent`, return the decisions
#: of every hook that ran, in order — a sequence, a single decision, or ``None``
#: for "nothing fired". Discovery, matching and execution are all the host's.
HookFn = Callable[[HookEvent], Union[None, HookDecision, Sequence[HookDecision]]]


# ── observability seams ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class LoopEvent:
    """One thing the loop did, offered to the injected observer.

    ``kind`` is a stable token (``turn`` / ``step`` / ``hook`` / ``phase`` /
    ``degradation`` / ``exit``); branch on it, never on ``detail``'s free text.
    """

    kind: str
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LoopDegradation:
    """One recorded, host-visible degradation (constraint C3).

    Never inferred: every non-nominal path constructs one of these and puts it
    on :attr:`LoopOutcome.degradations`, rather than silently returning a value
    that looks like success. ``code`` is from the ``DEGRADED_*`` vocabulary.
    """

    code: str
    reason: str
    step_index: int = 0
    model_turns: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "reason": self.reason,
            "step_index": self.step_index,
            "model_turns": self.model_turns,
        }


#: A ``complete`` performs one model turn given the running message list.
CompleteFn = Callable[[list[dict[str, Any]]], ModelResponse]

#: A per-step progress sink ``(step_index, tool, arguments, ok)``. The
#: *arguments* are handed over raw: upstream this position carried a label
#: rendered by a TUI module, which is exactly the front dependency this package
#: must not have — a host that wants a label renders its own. A phase notice
#: arrives with an empty ``tool`` and the notice text in the third position.
ProgressFn = Callable[[int, str, Any, bool], None]

#: An observability sink. Replaces both the telemetry span tree and the flight
#: feed upstream. Never control-bearing; a raise disables it and is recorded.
ObserverFn = Callable[[LoopEvent], None]
