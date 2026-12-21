"""The loop's honest-incompletion classification and outcome (moved from `loop`)."""

from __future__ import annotations

from typing import Optional

from embodiment.contract import INCOMPLETE, NO_RESULT_PRODUCED, OK, IncompletionRecord
from embodiment.loop_constants import EXIT_BUDGET, EXIT_FINISHED
from embodiment.loop_types import LoopOutcome
from embodiment.loop_work import _Work

# ── honest incompletion ───────────────────────────────────────────────────────

#: Substring markers indicating a summary merely *describes* a deliverable it
#: never produced, or admits it is unfinished. Matched case-insensitively.
_META_MARKERS: tuple[str, ...] = (
    "need to continue",
    "remaining work",
    "i have read",
    "i will ",
    "next i ",
    "to be implemented",
    "not yet implemented",
    "need to implement",
)

_REASON_ADVICE: dict[str, str] = {
    "write-no-changes": "re-scope or take over: the run finished without changing any files.",
    "empty-deliverable": (
        "re-run with a tighter scope or take over: the finish produced no usable deliverable."
    ),
    "budget-exhausted": (
        "split the task or raise max_steps: the run exhausted its budget before delivering."
    ),
    "no-progress-zero-steps": (
        "check the model's tool-calling support or escalate to another model: "
        "the run made zero tool calls."
    ),
}


def _is_meta(summary: str) -> bool:
    lower = summary.lower()
    return any(marker in lower for marker in _META_MARKERS)


def _classify_incompletion(
    *,
    outcome: str,
    write_intent: bool,
    changed_files: int,
    summary: str,
    step_count: int,
) -> Optional[IncompletionRecord]:
    """Classify a finished work item as complete, or say honestly why it is not.

    Pure and deterministic. Returns ``None`` when a deliverable is present:
    for a write-intent task any file change counts (even a wrong one is not an
    *absence*), and a clean finish reporting a substantive non-meta result is a
    legitimate "no change needed"; for a read-intent task the summary IS the
    deliverable, regardless of how the loop exited — a forced-synthesis answer
    at budget exhaustion still delivered.
    """
    stripped = summary.strip()
    substantive = bool(stripped) and stripped != NO_RESULT_PRODUCED and not _is_meta(stripped)

    if write_intent:
        if changed_files >= 1:
            return None
        if outcome == EXIT_FINISHED and substantive:
            return None
    elif substantive:
        return None

    if step_count == 0:
        reason = "no-progress-zero-steps"
    elif outcome == EXIT_BUDGET:
        reason = "budget-exhausted"
    elif write_intent and changed_files == 0:
        reason = "write-no-changes"
    else:
        reason = "empty-deliverable"

    return IncompletionRecord(
        reason=reason,
        evidence=(
            f"exit={outcome!r} with {changed_files} changed file(s) over {step_count} step(s)"
        ),
        recommendation=_REASON_ADVICE[reason],
    )


def _maybe_flag_incompletion(ctx: _Work, outcome: str) -> None:
    """Attach an incompletion record when the run produced no deliverable."""
    if not ctx.controls.incompletion:
        return
    record = _classify_incompletion(
        outcome=outcome,
        write_intent=ctx.controls.write_intent,
        changed_files=len(ctx.result.changed_files),
        summary=ctx.result.summary or "",
        step_count=ctx.result.stats.step_count,
    )
    if record is None:
        return
    ctx.result.incompletion = record
    if ctx.result.status == OK:
        ctx.result.status = INCOMPLETE


def _outcome(ctx: _Work, exit_reason: str) -> LoopOutcome:
    """Assemble the drive's outcome — its result, its exit, and its own ledgers.

    One builder for both exit paths (the ordinary return and the aborted
    re-raise) so a ledger can never reach one and be forgotten on the other.
    """
    return LoopOutcome(
        result=ctx.result,
        exit_reason=exit_reason,
        hook_firings=ctx.firings,
        degradations=ctx.degradations,
        spawns=ctx.spawns,
        child_model_turns=ctx.child_turns,
        spawn_allowance_remaining=ctx.allowance,
    )
