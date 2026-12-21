"""The loop's presence and continuity seams, controls and outcome (moved from `loop`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable

from embodiment.contract import ContextPacket, Task, TaskResult, WorkAborted
from embodiment.loop_constants import _DEFAULT_CONTINUE_NUDGES
from embodiment.loop_seams import HookFiring, LoopDegradation
from embodiment.subagent import NO_SPAWNS, SpawnRecord

# ── the presence seam ─────────────────────────────────────────────────────────


@runtime_checkable
class PresenceSink(Protocol):
    """What the loop calls to keep an app feeling attended-to between acts.

    Deliberately re-declared here rather than imported from
    :mod:`embodiment.presence_engine`: presence *consumes* the loop, never the
    reverse, and this module must stay importable without pulling the pump in.
    The shape is the pump's ``PresenceSink`` exactly, so the real
    ``PresenceEngine`` satisfies it structurally (``tests/test_loop.py`` proves
    it by driving one).

    With no sink — or an inactive one — the loop is byte-identical to a loop
    with no presence at all: nothing is called, nothing is recorded.

    These three beats are the whole REQUIRED protocol. The loop additionally
    *probes* for an optional fourth, ``on_terminal_boundary(step_count=…)``,
    and drives it ONCE at drive end — after the turn loop has exited, on every
    exit reason, before the completion boundary and before any forced synthesis
    turn (see :func:`_presence_terminal`). A sink without it sees exactly
    today's behaviour: the probe finds nothing, no fallback beat is invented,
    and the drive is byte-identical to one with no terminal beat at all. That
    is why it is not declared here.
    """

    @property
    def active(self) -> bool: ...

    def acknowledge(self, packet: Optional[ContextPacket]) -> Any: ...

    def on_operator_message(self, text: str) -> Any: ...

    def on_progress_boundary(self, *, step_count: int = 0, phase_changed: bool = False) -> Any: ...


#: Polled once per turn boundary for pending operator text. Non-blocking by
#: contract; the loop routes each message to the presence sink and does NOT
#: inject it into the model conversation — deciding whether an operator's aside
#: becomes guidance for the acting model is host policy, not the pump's.
OperatorInboxFn = Callable[[], Optional[Sequence[str]]]


# ── the continuity seam (task t14's injection point) ──────────────────────────

#: Before a consequential action — fired per tool call, before ``pre_tool``.
BOUNDARY_ACTION = "before-action"
#: Before final completion — fired once, after the loop, before the summary is
#: resolved.
BOUNDARY_COMPLETION = "before-completion"
#: Before durable memory — fired once, last, with the result fully populated.
BOUNDARY_MEMORY = "before-memory"
#: The three boundaries issue #2 names. The loop owns *when*; it owns no policy.
LOOP_BOUNDARIES = (BOUNDARY_ACTION, BOUNDARY_COMPLETION, BOUNDARY_MEMORY)


@dataclass(frozen=True)
class Boundary:
    """The lived-sequence position handed to the continuity seam."""

    name: str
    task: Task
    result: TaskResult
    step_index: int = 0
    model_turns: int = 0
    tool: Optional[str] = None
    arguments: Optional[dict[str, Any]] = None


#: The continuity injection point. The loop CALLS it and ignores whatever comes
#: back: coherence asks whether an action makes *sense*, while whether it is
#: *permitted* belongs to the capability layer (the hook seam above and the
#: host's own executor). Task t14 fills this in; nothing here is policy.
ContinuityFn = Callable[[Boundary], Any]


# ── controls ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LoopControls:
    """The loop's own knobs. Every default is the strict no-op.

    Fields
    ------
    context_budget:
        Token budget the running history is windowed to before every turn, and
        the starting point of the shrink-and-retry ladder. ``None`` disables
        both — no windowing, and a degradable error propagates on first sight.
    count_tokens:
        The counter handed to :func:`~embodiment.context.window_messages`;
        ``None`` uses its char estimate.
    max_overflow_retries:
        Cap on the reactive shrink-and-retry attempts after a degradable error.
    max_continue_nudges:
        How many prose-only turns are nudged toward finishing before the loop
        stops. Each nudge spends a model turn from ``max_steps``.
    synthesis:
        Whether a summary-less exit gets ONE forced no-tools synthesis turn, so
        a full-token run that never answered still returns a usable partial.
        The turn is paid for out of ``max_steps``, not added to it: arming this
        reserves one model turn from the reading budget and the synthesis is
        skipped outright once the budget is spent, so the total number of
        ``complete`` calls a drive makes never exceeds ``max_steps``.
    incompletion:
        Whether a run that produced no deliverable is flagged with an
        :class:`~embodiment.contract.IncompletionRecord`.
    write_intent:
        Whether this task was expected to change files — the one input the
        incompletion classifier cannot derive. Upstream this came from a
        role-registry lookup; here the host states it.
    """

    context_budget: Optional[int] = None
    count_tokens: Optional[Callable[[list[dict[str, Any]]], int]] = None
    max_overflow_retries: int = 3
    max_continue_nudges: int = _DEFAULT_CONTINUE_NUDGES
    synthesis: bool = True
    incompletion: bool = True
    write_intent: bool = True


@dataclass(frozen=True)
class LoopOutcome:
    """What one drive produced: the result, how it ended, and the loop's ledgers.

    ``hook_firings`` and ``degradations`` live here rather than on
    :class:`~embodiment.contract.TaskResult` because they are the *loop's* record
    of its own conduct, not part of the artifact shape every seam shares.
    """

    result: TaskResult
    exit_reason: str
    hook_firings: list[HookFiring] = field(default_factory=list)
    degradations: list[LoopDegradation] = field(default_factory=list)
    spawns: list[SpawnRecord] = field(default_factory=list)
    """Every spawn attempt this drive made, granted or refused, in order. Empty
    for a drive that delegated nothing."""
    child_model_turns: int = 0
    """Model turns spent by descendants and charged against this drive's
    ``max_steps``. ``result.stats.model_turns`` stays the drive's OWN
    completions — the two are reported separately rather than summed, because a
    parent that claims turns it never took is exactly the overclaim C3 exists to
    prevent. The budget the loop enforces is their sum."""
    spawn_allowance_remaining: int = NO_SPAWNS
    """How many more children this drive could still have created when it
    ended. Visible so an operator can see the bound, not just trust it."""


class LoopAborted(WorkAborted):
    """The injected seam raised mid-loop; carries the partial work.

    A :class:`~embodiment.contract.WorkAborted` (so a host catching that still
    catches this) whose :attr:`outcome` additionally carries the loop's own
    ledgers, which the contract's exception has no field for. The original
    exception is the ``__cause__``.
    """

    def __init__(self, outcome: LoopOutcome) -> None:
        super().__init__(outcome.result)
        self.outcome = outcome
