"""The loop's turn loop and terminal shaping (moved unchanged from `loop`)."""

from __future__ import annotations

from collections import Counter
from typing import Optional

from embodiment.contract import INCOMPLETE, NO_RESULT_PRODUCED, ModelResponse, SubResult
from embodiment.loop.constants import (
    _EMPTY_FINISH_PROMPT,
    _FINISH_NUDGE,
    _PHASE_SYNTHESIZING,
    _SYNTHESIS_PROMPT,
    DEGRADED_PROGRESS,
    DEGRADED_SPAWN_DUPLICATE,
    DEGRADED_SYNTHESIS,
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_STOPPED,
)
from embodiment.loop.hooks import _assistant_message, _parse_literal_finish
from embodiment.loop.subagent import _turns_spent
from embodiment.loop.tools import _complete_with_degradation, _run_tool_calls
from embodiment.loop.work import _degrade, _drain_operator_inbox, _observe, _Work

# ── the turn loop ─────────────────────────────────────────────────────────────


def _account_turn(ctx: _Work, resp: ModelResponse) -> None:
    """Per-turn bookkeeping: usage, turn count, generated sizes, last prose."""
    ctx.result.usage.add(resp.prompt_tokens, resp.completion_tokens)
    ctx.result.stats.model_turns += 1
    ctx.result.stats.add_generated(reasoning=resp.reasoning, answer=resp.content)
    if resp.content:
        ctx.last_substantive = resp.content
    _observe(
        ctx,
        "turn",
        resp.content[:200],
        model_turns=ctx.result.stats.model_turns,
        tool_calls=len(resp.tool_calls),
    )


def _handle_no_tool_turn(ctx: _Work, resp: ModelResponse, nudges: int) -> tuple[int, Optional[str]]:
    """Handle a turn that requested no tool — nudge up to the cap, else stop.

    The contract is to finish; a bare prose turn is usually the model trailing
    off mid-task. Returns ``(nudges, exit_or_None)``. Under the cap it appends
    the prose plus a one-line reminder and lets the loop continue — spending a
    model turn from the same budget, never extending it. At the cap it returns
    :data:`EXIT_STOPPED` WITHOUT setting a summary: the trailing prose is often
    a mid-thought trail-off, so leaving the summary empty lets the forced
    synthesis produce a clean one, with the prose surviving as the floor.
    """
    recovered = _parse_literal_finish(resp.content or "")
    if recovered is not None:
        # The "no-tool turn" may actually BE the finish, emitted as literal
        # markup. Re-parse it rather than nudging a model that already answered.
        ctx.result.summary = recovered
        ctx.result.finish_recovered = "literal-markup"
        return nudges, EXIT_FINISHED
    if nudges < ctx.controls.max_continue_nudges:
        if resp.content:
            ctx.messages.append({"role": "assistant", "content": resp.content})
        ctx.messages.append({"role": "user", "content": _FINISH_NUDGE})
        return nudges + 1, None
    return nudges, EXIT_STOPPED


def _advance_turn(ctx: _Work, resp: ModelResponse, nudges: int) -> tuple[int, Optional[str]]:
    """Process one turn; return ``(nudges, exit_reason_or_None)``."""
    if not resp.tool_calls:
        return _handle_no_tool_turn(ctx, resp, nudges)
    ctx.messages.append(_assistant_message(ctx, resp))
    if _run_tool_calls(ctx, resp.tool_calls):
        return nudges, EXIT_FINISHED
    return nudges, None


def _work_loop(ctx: _Work, max_steps: int) -> str:
    """Run the bounded turn loop; return one of the three ``EXIT_*`` constants.

    Each turn: poll the operator inbox, window the history to the context budget
    (if set), call ``complete`` through the bounded degradation ladder, account
    the turn, then either run its tool calls or handle a no-tool turn.

    The budget counts *successful model turns*, not raw iterations, and nothing
    in this function adds to it. It counts them through :func:`_turns_spent`,
    which is this drive's own turns PLUS every turn its children reported —
    so a subagent draws down the same budget and is not a fourth way to exceed
    it. There are exactly three ``return`` statements and no ``raise``:
    whatever the injected ``complete`` raises propagates to :func:`run`, which
    preserves the partial — that is the host's failure surfacing, not a fourth
    way for the loop to decide it is done.
    """
    nudges = 0
    budget = max(1, max_steps)
    while _turns_spent(ctx) < budget:
        _drain_operator_inbox(ctx)
        resp = _complete_with_degradation(ctx)
        _account_turn(ctx, resp)
        nudges, exit_reason = _advance_turn(ctx, resp, nudges)
        if exit_reason == EXIT_FINISHED:
            return EXIT_FINISHED
        if exit_reason == EXIT_STOPPED:
            return EXIT_STOPPED
    return EXIT_BUDGET


# ── terminal shaping ──────────────────────────────────────────────────────────


def _finalize_stats(ctx: _Work, *, started_at: str, duration_seconds: float, model: str) -> None:
    """Fill the work-item-level stats known only at loop exit.

    Called on EVERY exit path — finish, stop, budget, and the aborted path — so
    even a partial drive carries populated stats. The executor's ledger
    attributes are optional: a minimal stand-in reports zero rather than raising.
    """
    result = ctx.result
    stats = result.stats
    stats.request = ctx.task.instruction
    stats.engine = ctx.task.engine
    stats.model = model
    stats.started_at = started_at
    stats.duration_seconds = duration_seconds
    stats.step_count = len(result.steps)
    stats.tool_counts = dict(Counter(step.tool for step in result.steps))
    stats.files_changed = len(result.changed_files)
    stats.bytes_written = _executor_int(ctx, "bytes_written")


def _executor_int(ctx: _Work, name: str) -> int:
    """Read an optional integer ledger attribute; 0 when absent or unusable."""
    try:
        return int(getattr(ctx.executor, name, 0) or 0)
    except (TypeError, ValueError) as exc:
        _degrade(ctx, DEGRADED_PROGRESS, f"executor.{name} unreadable: {exc}")
        return 0


def _snapshot_executor_ledger(ctx: _Work) -> None:
    """Copy the executor's optional ledgers onto the result, on every exit path."""
    changed = getattr(ctx.executor, "changed", None)
    if changed:
        try:
            ctx.result.changed_files = sorted(str(path) for path in changed)
        except TypeError as exc:
            _degrade(ctx, DEGRADED_PROGRESS, f"executor.changed unreadable: {exc}")
    sub_results = getattr(ctx.executor, "sub_results", None)
    if sub_results:
        # EXTEND, never replace: the loop already appended a SubResult for every
        # child it minted through the subagent seam, and an executor that keeps
        # its own ledger must not silently drop them. For a drive that spawned
        # nothing this is exactly the old assignment.
        #
        # But extend does not mean duplicate. An executor that both delegates a
        # spawn to the loop AND ledgers that same child would otherwise land the
        # child twice — and ``SubResult`` carries ``usage``, whose contract has
        # the reader summing children explicitly, so a doubled entry silently
        # doubles that child's cost. The loop's own record wins (it stamped the
        # lineage); the executor's copy is dropped with a record, never quietly.
        minted = {sub.task_id for sub in ctx.result.sub_results}
        kept: list[SubResult] = []
        for sub in sub_results:
            task_id = getattr(sub, "task_id", None)
            if task_id is not None and task_id in minted:
                _degrade(
                    ctx,
                    DEGRADED_SPAWN_DUPLICATE,
                    f"executor.sub_results repeated child {task_id}; kept the loop's own record",
                )
                continue
            kept.append(sub)
        ctx.result.sub_results = [*ctx.result.sub_results, *kept]


def _maybe_force_synthesis(ctx: _Work, outcome: str) -> None:
    """Force ONE no-tools synthesis turn when a context-rich run has no summary.

    Fires on any exit, guarded on an empty summary (an answered run is never
    touched), on at least one step having happened (nothing read, nothing to
    synthesise), and on a model turn still being left in the drive's budget.
    This is the most expensive failure mode — a full token spend with zero
    output — turned into a usable partial.

    The turn is *inside* ``max_steps``: :func:`run` holds one turn back from the
    reading budget when synthesis is armed, and the budget check below is what
    makes that reservation binding rather than advisory. A degenerate budget
    (one turn, all of it spent reading) simply gets no synthesis.

    Best-effort: a failure leaves the summary untouched, records a degradation,
    and lets the caller fall through to the last-substantive rung.
    """
    if not ctx.controls.synthesis:
        return
    if ctx.result.summary or ctx.result.stats.step_count <= 0:
        return
    if _turns_spent(ctx) >= ctx.turn_budget:
        return
    prompt = _EMPTY_FINISH_PROMPT if outcome == EXIT_FINISHED else _SYNTHESIS_PROMPT
    ctx.messages.append({"role": "user", "content": prompt})
    try:
        resp = _complete_with_degradation(ctx, phase=_PHASE_SYNTHESIZING)
    except Exception as exc:  # noqa: BLE001  # a finalize-time turn never raises
        _degrade(ctx, DEGRADED_SYNTHESIS, f"{type(exc).__name__}: {exc}")
        return
    _account_turn(ctx, resp)
    content = (resp.content or "").strip()
    if content:
        ctx.result.summary = content


def _resolve_terminal_summary(ctx: _Work, outcome: str) -> None:
    """Resolve the summary on an exit that produced none.

    Precedence: a real finish summary, then ONE forced synthesis turn, then the
    last substantive prose the model produced across the whole drive, then the
    :data:`~embodiment.contract.NO_RESULT_PRODUCED` sentinel — a machine-readable
    marker, so a caller can tell "no result" from a short one.
    """
    _maybe_force_synthesis(ctx, outcome)
    if not ctx.result.summary:
        ctx.result.summary = ctx.last_substantive or NO_RESULT_PRODUCED


def _apply_outcome_flags(ctx: _Work, outcome: str) -> None:
    """Map the exit reason onto the result's partial-state flags and status.

    ``not_finished`` is the budget case, ``stopped_without_finish`` the no-tool
    stop; they are orthogonal, and a clean finish leaves both False with status
    ``ok``. Any other exit is ``incomplete`` — honest status, never a bare ``ok``
    on a run that did not deliver.
    """
    result = ctx.result
    result.not_finished = outcome == EXIT_BUDGET
    result.stopped_without_finish = outcome == EXIT_STOPPED
    if outcome != EXIT_FINISHED:
        result.status = INCOMPLETE
