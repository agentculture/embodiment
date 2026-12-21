"""The loop's drive context and its observability, presence and continuity bindings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from embodiment.contract import Task, TaskResult
from embodiment.loop_constants import (
    _PHASE_SYNTHESIZING,
    DEGRADED_CONTINUITY,
    DEGRADED_OBSERVER,
    DEGRADED_PRESENCE,
    DEGRADED_PROGRESS,
)
from embodiment.loop_seams import (
    CompleteFn,
    HookFiring,
    HookFn,
    LoopDegradation,
    LoopEvent,
    ObserverFn,
    ProgressFn,
    ToolExecutor,
)
from embodiment.loop_types import (
    Boundary,
    ContinuityFn,
    LoopControls,
    OperatorInboxFn,
    PresenceSink,
)
from embodiment.subagent import NO_SPAWNS, SpawnRecord, SubagentFn

# ── the drive context ─────────────────────────────────────────────────────────


@dataclass
class _Work:
    """The fixed collaborators threaded through one drive's helpers.

    ``result`` and ``messages`` are mutated *through* these references; the
    remaining fields are set once by :func:`run` and read thereafter.
    """

    complete: CompleteFn
    executor: ToolExecutor
    task: Task
    result: TaskResult
    messages: list[dict[str, Any]]
    controls: LoopControls
    hooks: Optional[HookFn] = None
    progress: Optional[ProgressFn] = None
    observer: Optional[ObserverFn] = None
    presence: Optional[PresenceSink] = None
    operator_inbox: Optional[OperatorInboxFn] = None
    continuity: Optional[ContinuityFn] = None
    subagent: Optional[SubagentFn] = None
    firings: list[HookFiring] = field(default_factory=list)
    degradations: list[LoopDegradation] = field(default_factory=list)
    spawns: list[SpawnRecord] = field(default_factory=list)
    last_substantive: str = ""
    observer_failed: bool = False
    presence_armed: bool = False
    #: Whether the drive's ONE terminal presence beat has been driven. Written
    #: only by :func:`_presence_terminal`, and read by :func:`_emit_phase` so
    #: the forced-synthesis phase notice cannot become a second one.
    terminal_beat_fired: bool = False
    #: The whole drive's model-turn budget — the reading budget the turn loop
    #: runs against PLUS any reserved synthesis turn. Nothing spends past it.
    turn_budget: int = 1
    #: The turn loop's own budget: ``turn_budget`` less any synthesis reserve.
    #: What a child may borrow is measured against THIS, so lending to a child
    #: cannot eat the reserved final answer.
    reading_budget: int = 1
    #: How many more children this drive may create, tree-wide. Seeded once from
    #: the host's ``spawn_allowance`` and thereafter only ever passed through
    #: ``attenuate`` — there is no other writer, which is what makes the depth
    #: bound structural rather than conventional.
    allowance: int = NO_SPAWNS
    #: Ancestor task ids, root first. Handed to every child so a subagent tree
    #: is walkable from artifacts alone.
    lineage: tuple[str, ...] = ()
    #: Model turns descendants spent, charged against ``turn_budget``.
    child_turns: int = 0


# ── observability helpers (never control-bearing, never silent) ───────────────


def _observe(ctx: _Work, kind: str, detail: str = "", **data: Any) -> None:
    """Offer one event to the injected observer.

    A raising observer is recorded ONCE and then disabled for the rest of the
    drive — retrying a broken sink would spam the ledger, and dropping it
    silently would hide a real breakage.
    """
    if ctx.observer is None or ctx.observer_failed:
        return
    try:
        ctx.observer(LoopEvent(kind=kind, detail=detail, data=dict(data)))
    except Exception as exc:  # noqa: BLE001  # observability never aborts a drive
        ctx.observer_failed = True
        _degrade(ctx, DEGRADED_OBSERVER, f"{type(exc).__name__}: {exc}")


def _degrade(ctx: _Work, code: str, reason: str) -> None:
    """Record a degradation on the ledger and offer it to the observer (C3)."""
    record = LoopDegradation(
        code=code,
        reason=reason,
        step_index=len(ctx.result.steps),
        model_turns=ctx.result.stats.model_turns,
    )
    ctx.degradations.append(record)
    _observe(ctx, "degradation", reason, **record.to_dict())


def _emit_progress(ctx: _Work, step_index: int, tool: str, arguments: Any, ok: bool) -> None:
    """Fire the per-step progress sink. Observability, never control."""
    _observe(ctx, "step", tool, step_index=step_index, ok=ok)
    if ctx.progress is None:
        return
    try:
        ctx.progress(step_index, tool, arguments, ok)
    except Exception as exc:  # noqa: BLE001  # a sink must never abort a drive
        _degrade(ctx, DEGRADED_PROGRESS, f"{type(exc).__name__}: {exc}")


def _emit_phase(ctx: _Work, detail: str) -> None:
    """Announce, through the same sink, that a model completion is in flight.

    Encoded with an EMPTY tool name so a sink renders a standalone phase line
    rather than a ``step N:`` line. The step index carries the LIVE step count.

    The synthesis phase notice used to BE the drive's terminal boundary. It is
    not any more (issue #23): a forced synthesis turn happens only on a
    summary-less exit, so a drive that finished cleanly announced no such phase
    and got no terminal beat at all — on exactly the workload the loss was
    measured on. :func:`_presence_terminal` now fires that beat once at drive
    end, on every exit, and this notice is a plain phase notice again.

    One consequence is guarded here rather than left to ordering luck: on the
    exits that DO force synthesis, the terminal beat has already been driven by
    the time this runs, so announcing the phase to a terminal-capable sink would
    offer it a boundary after its last one — starting the very session issue #17
    proved strands. So the notice is skipped for that sink, and kept verbatim
    for a three-beat sink, which never had a terminal beat to be after.
    """
    _observe(ctx, "phase", detail)
    if not (detail == _PHASE_SYNTHESIZING and ctx.terminal_beat_fired):
        _presence_boundary(ctx, phase_changed=True)
    if ctx.progress is None:
        return
    try:
        ctx.progress(len(ctx.result.steps), "", detail, True)
    except Exception as exc:  # noqa: BLE001  # a sink must never abort a drive
        _degrade(ctx, DEGRADED_PROGRESS, f"{type(exc).__name__}: {exc}")


# ── the presence binding ──────────────────────────────────────────────────────


def _presence_arm(ctx: _Work) -> None:
    """Resolve whether the presence lane is live, once, before the first step.

    An inactive sink is indistinguishable from no sink: ``active`` is read once
    here and never again, so a sink cannot arm itself mid-drive and change a
    run's shape halfway through.
    """
    if ctx.presence is None:
        return
    try:
        ctx.presence_armed = bool(ctx.presence.active)
    except Exception as exc:  # noqa: BLE001  # presence never aborts a drive
        _degrade(ctx, DEGRADED_PRESENCE, f"{type(exc).__name__}: {exc}")


def _presence_acknowledge(ctx: _Work) -> None:
    """Call ``acknowledge`` exactly once, before the loop takes its first step."""
    if not ctx.presence_armed or ctx.presence is None:
        return
    try:
        ctx.presence.acknowledge(ctx.task.context_packet)
    except Exception as exc:  # noqa: BLE001  # presence never aborts a drive
        _degrade(ctx, DEGRADED_PRESENCE, f"{type(exc).__name__}: {exc}")


def _presence_boundary(ctx: _Work, *, phase_changed: bool = False) -> None:
    """Drive one progress beat — once per step, and once per phase notice."""
    if not ctx.presence_armed or ctx.presence is None:
        return
    try:
        ctx.presence.on_progress_boundary(
            step_count=len(ctx.result.steps), phase_changed=phase_changed
        )
    except Exception as exc:  # noqa: BLE001  # presence never aborts a drive
        _degrade(ctx, DEGRADED_PRESENCE, f"{type(exc).__name__}: {exc}")


def _presence_terminal(ctx: _Work) -> None:
    """Drive the LAST beat of a drive — exactly once, on every exit reason.

    The beat rides an OPTIONAL fourth sink method, ``on_terminal_boundary``,
    probed for rather than required: a sink written against the three-beat
    :class:`PresenceSink` protocol has none, and gets **nothing** here — no
    invented fallback beat, so its drive stays byte-identical to today's.

    Three properties are the contract, and each is held by construction rather
    than by convention:

    * **Once.** :func:`run` calls this from the one place all three exits
      converge on, and ``terminal_beat_fired`` closes the door behind it so no
      later announcement can drive a second one.
    * **On every exit.** It is placed after :func:`_work_loop` returns, so
      ``finish``, ``stopped`` and ``budget`` reach it identically. It used to
      ride the forced-synthesis phase notice, which only a summary-less exit
      ever announces — so a clean finish fired none at all (issue #23), on
      exactly the runs the counsel loss was measured on.
    * **Early enough to still matter.** It runs BEFORE the completion boundary
      and before :func:`_resolve_terminal_summary`, so counsel delivered here is
      in ``ctx.messages`` before a forced synthesis turn is composed and can
      still change the answer. Fired after that turn it could only reach the
      durable record. On a clean finish there is no later turn by construction;
      the counsel reaches the host and the record, and the loop does not pretend
      otherwise by manufacturing one.

    The aborted path never reaches this — deliberately. A raising seam is not an
    exit reason (``_work_loop`` returns only the three), there is no synthesis
    turn and no durable write on that path, and a last beat there would deliver
    counsel into a host that is already handling an exception.

    Presence still never aborts a drive: a probe or a beat that raises degrades.
    """
    if ctx.terminal_beat_fired or not ctx.presence_armed or ctx.presence is None:
        return
    beat = getattr(ctx.presence, "on_terminal_boundary", None)
    if beat is None:
        return
    # Latched BEFORE the call: a beat that raises has still had its one turn.
    ctx.terminal_beat_fired = True
    try:
        beat(step_count=len(ctx.result.steps))
    except Exception as exc:  # noqa: BLE001  # presence never aborts a drive
        _degrade(ctx, DEGRADED_PRESENCE, f"{type(exc).__name__}: {exc}")


def _drain_operator_inbox(ctx: _Work) -> None:
    """Poll the injected inbox at a turn boundary and route what it holds.

    The loop routes; it does not relay into the model conversation. Whether an
    operator's aside becomes guidance for the acting model is the host's call.
    """
    if ctx.operator_inbox is None:
        return
    try:
        pending = ctx.operator_inbox() or ()
    except Exception as exc:  # noqa: BLE001  # an inbox never aborts a drive
        _degrade(ctx, DEGRADED_PRESENCE, f"operator inbox: {type(exc).__name__}: {exc}")
        return
    for text in pending:
        _observe(ctx, "operator", text)
        if not ctx.presence_armed or ctx.presence is None:
            continue
        try:
            ctx.presence.on_operator_message(text)
        except Exception as exc:  # noqa: BLE001  # presence never aborts a drive
            _degrade(ctx, DEGRADED_PRESENCE, f"{type(exc).__name__}: {exc}")


# ── the continuity binding ────────────────────────────────────────────────────


def _boundary(ctx: _Work, name: str, **extra: Any) -> None:
    """Offer one lived-sequence boundary to the continuity seam.

    The return value is discarded by design (see :data:`ContinuityFn`), and a
    raising seam degrades: a memory or coherence subsystem that is down must
    never take the work item with it.
    """
    if ctx.continuity is None:
        return
    point = Boundary(
        name=name,
        task=ctx.task,
        result=ctx.result,
        step_index=len(ctx.result.steps),
        model_turns=ctx.result.stats.model_turns,
        **extra,
    )
    try:
        ctx.continuity(point)
    except Exception as exc:  # noqa: BLE001  # continuity never aborts a drive
        _degrade(ctx, DEGRADED_CONTINUITY, f"{name}: {type(exc).__name__}: {exc}")
