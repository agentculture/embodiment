"""The loop's public entry point, `run` (moved unchanged from `loop`)."""

from __future__ import annotations

import datetime
import time
from typing import Optional

from embodiment.contract import ERROR, OK, Task, TaskResult
from embodiment.loop.constants import _DEFAULT_SYSTEM, EVENT_FINISH, EVENT_TASK_START, EXIT_ABORTED
from embodiment.loop.hooks import _build_initial_content, _fire_hooks
from embodiment.loop.incomplete import _maybe_flag_incompletion, _outcome
from embodiment.loop.seams import CompleteFn, HookFn, ObserverFn, ProgressFn, ToolExecutor
from embodiment.loop.turns import (
    _apply_outcome_flags,
    _finalize_stats,
    _resolve_terminal_summary,
    _snapshot_executor_ledger,
    _work_loop,
)
from embodiment.loop.types import (
    BOUNDARY_COMPLETION,
    BOUNDARY_MEMORY,
    ContinuityFn,
    LoopAborted,
    LoopControls,
    LoopOutcome,
    OperatorInboxFn,
    PresenceSink,
)
from embodiment.loop.work import (
    _boundary,
    _observe,
    _presence_acknowledge,
    _presence_arm,
    _presence_terminal,
    _Work,
)
from embodiment.subagent import NO_SPAWNS, SubagentFn, as_count

# ── the public entry point ────────────────────────────────────────────────────


def run(
    complete: CompleteFn,
    task: Task,
    *,
    executor: ToolExecutor,
    max_steps: int,
    system_prompt: Optional[str] = None,
    hooks: Optional[HookFn] = None,
    progress: Optional[ProgressFn] = None,
    observer: Optional[ObserverFn] = None,
    presence: Optional[PresenceSink] = None,
    operator_inbox: Optional[OperatorInboxFn] = None,
    continuity: Optional[ContinuityFn] = None,
    subagent: Optional[SubagentFn] = None,
    spawn_allowance: int = NO_SPAWNS,
    lineage: tuple[str, ...] = (),
    controls: Optional[LoopControls] = None,
    model: str = "",
    continued_from: Optional[str] = None,
) -> LoopOutcome:
    """Drive ``complete`` against ``task`` until finish, a prose stop, or the budget.

    Args:
        complete: the model seam — one call performs one model turn.
        task: the work item. Its ``context_packet`` (when present) is what the
            presence sink acknowledges.
        executor: the tool surface, injected. There is no default: what the
            model may do belongs to the host, always.
        max_steps: the model-turn budget, and the hard ceiling on how many times
            ``complete`` is called — by this drive AND by every descendant it
            spawns, whose reported turns are charged here. Nothing extends it:
            not a hook, not a finish nudge, not a subagent, not the forced
            synthesis turn (which is reserved out of the budget, never added to
            it). A degradable-error retry is the one thing that does not *count*
            against it, because a retried turn is the same turn — and that
            ladder is separately bounded.
        system_prompt: the first system message. The built-in default names no
            tool, because this loop may not assume a tool surface exists.
        hooks: the injected hook runner (see :data:`HookFn`). ``None`` means the
            lifecycle fires nothing and the drive is identical to a hook-free one.
        progress: per-step sink (see :data:`ProgressFn`).
        observer: observability sink (see :data:`ObserverFn`).
        presence: the optional presence pump (see :class:`PresenceSink`).
            ``None``, or a sink whose ``active`` is false, leaves the drive
            byte-identical to one with no presence at all.
        operator_inbox: polled once per turn boundary; each message is routed to
            the presence sink.
        continuity: the memory/coherence boundary seam (see
            :data:`ContinuityFn`) — observation only, filled in by task t14.
        subagent: the injected delegation seam (see
            :data:`~embodiment.subagent.SubagentFn`). ``None`` — the default —
            means a spawn request from the executor is refused and recorded;
            a drive whose executor never asks is byte-identical either way.
        spawn_allowance: how many children this drive may create, tree-wide.
            :data:`~embodiment.subagent.NO_SPAWNS` (the default) means none.
            **This number is the depth bound**: each child is minted with one
            less, a drive at zero cannot spawn, and the total descendants a
            drive with allowance ``a`` can ever create is ``2**a - 1``. It is
            declared once, here, by the host — every allowance below it comes
            from :func:`~embodiment.subagent.attenuate` and is strictly smaller.
        lineage: ancestor task ids, root first, for a drive that IS a child.
            A seam driving :class:`~embodiment.subagent.SubagentCall` passes
            ``call.lineage`` straight through. Empty at the root.
        controls: the loop's own knobs; every default is the strict no-op.
        model: the model id, recorded on the stats so the artifact is
            self-describing about which mind ran it.
        continued_from: the id of the work item this one continues, seeded onto
            the result **before the first step**. It has to arrive here rather
            than be set on the returned result, because the ``before-memory``
            continuity boundary fires *inside* this call — a host assigning it
            afterwards would always be too late, and the durable record would
            lose its ``supersedes`` edge. (colleague sets the same field from
            its CLI front after ``run`` returns, which is fine for the feedback
            lineage it reads back off an artifact, but not for a mid-run write.)

    Returns:
        A :class:`LoopOutcome` — the result, the exit reason, and the loop's own
        hook-firing, degradation and spawn ledgers, plus what the delegation
        cost (``child_model_turns``) and what allowance was left over.

    Raises:
        LoopAborted: when ``complete`` or the executor raised something the loop
            does not treat as a self-correcting step. The partial work is
            finalized onto the carried result first, so a host can persist a
            non-empty trace before surfacing the failure.
    """
    _controls = controls or LoopControls()
    result = TaskResult(task_id=task.id, status=OK, continued_from=continued_from)
    ctx = _Work(
        complete=complete,
        executor=executor,
        task=task,
        result=result,
        messages=[],
        controls=_controls,
        hooks=hooks,
        progress=progress,
        observer=observer,
        presence=presence,
        operator_inbox=operator_inbox,
        continuity=continuity,
        subagent=subagent,
        allowance=as_count(spawn_allowance),
        lineage=tuple(lineage),
    )
    ctx.messages = [
        {"role": "system", "content": system_prompt or _DEFAULT_SYSTEM},
        {"role": "user", "content": _build_initial_content(ctx)},
    ]

    _presence_arm(ctx)
    _presence_acknowledge(ctx)
    _fire_hooks(ctx, event=EVENT_TASK_START)  # observe-only: the return is discarded

    started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    start_monotonic = time.monotonic()

    # The synthesis reserve: one turn held back so a summary-less exit can still
    # answer WITHOUT the drive making more than ``max_steps`` completions. A
    # single-turn budget keeps its one reading turn and simply never synthesises.
    ctx.turn_budget = max(1, max_steps)
    reading_budget = ctx.turn_budget
    if _controls.synthesis and reading_budget > 1:
        reading_budget -= 1
    ctx.reading_budget = reading_budget

    aborted: Optional[Exception] = None
    # Not EXIT_BUDGET: if the seam raises, the loop never reached a budget
    # decision, and saying so would misreport the loop's own conduct.
    outcome = EXIT_ABORTED
    try:
        outcome = _work_loop(ctx, reading_budget)
    except Exception as exc:  # noqa: BLE001  # preserve partial work on any seam failure
        aborted = exc
        result.status = ERROR
        result.error = f"{type(exc).__name__}: {exc}"

    # finish — once, on every exit including the aborted path. Observe-only.
    _fire_hooks(ctx, event=EVENT_FINISH)
    _snapshot_executor_ledger(ctx)
    _finalize_stats(
        ctx,
        started_at=started_at,
        duration_seconds=round(time.monotonic() - start_monotonic, 6),
        model=model,
    )
    _observe(ctx, "exit", outcome, aborted=aborted is not None)

    if aborted is not None:
        result.summary = (
            result.summary
            or ctx.last_substantive
            or f"aborted after {len(result.steps)} step(s): {result.error}"
        )
        raise LoopAborted(_outcome(ctx, outcome)) from aborted

    _apply_outcome_flags(ctx, outcome)
    # The drive's ONE terminal presence beat, on every exit reason and before
    # both remaining consumers: the completion boundary a continuity seam reads
    # (which may fold the presence snapshot into a durable record) and the
    # forced synthesis turn, which is the last turn counsel can still change.
    _presence_terminal(ctx)
    _boundary(ctx, BOUNDARY_COMPLETION)
    _resolve_terminal_summary(ctx, outcome)
    # Re-finalize the turn-derived stats: a synthesis turn happens after the
    # loop, so its token spend must still reach the artifact.
    ctx.result.stats.duration_seconds = round(time.monotonic() - start_monotonic, 6)
    _maybe_flag_incompletion(ctx, outcome)
    _boundary(ctx, BOUNDARY_MEMORY)

    return _outcome(ctx, outcome)
