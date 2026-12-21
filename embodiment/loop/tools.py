"""The loop's per-call tool lifecycle and bounded completion (moved from `loop`)."""

from __future__ import annotations

from typing import Any, Optional

from embodiment.context import classify_degradable, is_media_rejection, window_messages
from embodiment.contract import ModelResponse, Step, TaskResult, ToolCall
from embodiment.loop.constants import (
    _OVERFLOW_SHRINK_FACTOR,
    _PHASE_THINKING,
    DECISION_DENY,
    DECISION_REWRITE,
    DEGRADED_CONTEXT_OVERFLOW,
    DEGRADED_MEDIA_REJECTED,
    DEGRADED_OVERFLOW_EXHAUSTED,
    EVENT_POST_TOOL,
    EVENT_PRE_TOOL,
)
from embodiment.loop.hooks import _fire_hooks, _tool_message
from embodiment.loop.seams import ToolError, ToolOutcome
from embodiment.loop.subagent import _delegate
from embodiment.loop.types import BOUNDARY_ACTION
from embodiment.loop.work import (
    _boundary,
    _degrade,
    _emit_phase,
    _emit_progress,
    _presence_boundary,
    _Work,
)
from embodiment.media import flatten_parts

# ── the per-call tool lifecycle ───────────────────────────────────────────────


def _apply_finish(result: TaskResult, outcome: ToolOutcome) -> None:
    """Record a finish — summary, then the optional destination/announcement.

    The two optionals are set only when the host declared them, so a finish
    without a goal-frame leaves those keys off the artifact.
    """
    result.summary = outcome.finish_summary or result.summary
    if outcome.destination:
        result.destination = outcome.destination
    if outcome.announcement:
        result.announcement = outcome.announcement


def _record_failed_step(
    ctx: _Work, call: ToolCall, arguments: dict[str, Any], step_index: int, message: str
) -> None:
    """The shared shape of a step that did not execute or did not succeed."""
    ctx.result.steps.append(Step(step_index, call.name, arguments, message, ok=False))
    ctx.messages.append(_tool_message(call.id, message))
    _emit_progress(ctx, step_index, call.name, arguments, ok=False)
    _presence_boundary(ctx)


def _run_tool_call(ctx: _Work, call: ToolCall) -> bool:
    """Run one tool call through its lifecycle; return whether it finished.

    Owns the per-call sequence: the continuity boundary, the ``pre_tool`` hook
    (first deny/rewrite wins), execution, the ``post_tool`` hook, and finish
    detection. A denied or failed call still fires ``post_tool`` — the event
    observes the *attempt*, not only the success.
    """
    step_index = len(ctx.result.steps)
    arguments = call.arguments

    _boundary(ctx, BOUNDARY_ACTION, tool=call.name, arguments=dict(arguments))

    decision = _fire_hooks(ctx, event=EVENT_PRE_TOOL, tool=call.name, arguments=arguments)
    kind = decision.decision if decision is not None else None
    if kind == DECISION_DENY:
        reason = (decision and decision.reason) or "denied by a pre_tool hook"
        _record_failed_step(ctx, call, arguments, step_index, reason)
        _fire_hooks(ctx, event=EVENT_POST_TOOL, tool=call.name, arguments=arguments)
        return False
    if kind == DECISION_REWRITE and decision is not None and decision.arguments is not None:
        arguments = decision.arguments

    try:
        outcome = ctx.executor.execute(call.name, arguments)
    except (ToolError, KeyError, TypeError, ValueError) as exc:
        # ToolError is the executor's own contract. KeyError/TypeError/ValueError
        # are the argument-shaped residue of a malformed MODEL tool call. Either
        # way it costs ONE non-ok step with a self-correcting message — never the
        # run. Anything else (OSError, AttributeError, …) is a genuine harness
        # bug and still aborts loudly.
        msg = (
            str(exc)
            if isinstance(exc, ToolError)
            else f"bad tool arguments: {type(exc).__name__}: {exc}"
        )
        _record_failed_step(ctx, call, arguments, step_index, f"error: {msg}")
        _fire_hooks(ctx, event=EVENT_POST_TOOL, tool=call.name, arguments=arguments)
        return False

    # Delegation resolves BEFORE the step is recorded, so the child's summary
    # (or the reason no child ran) is part of the tool result the model reads.
    # With no spawn request this returns the same object and ``ok=True``.
    outcome, ok = _delegate(ctx, call, outcome)

    ctx.result.steps.append(Step(step_index, call.name, arguments, outcome.result, ok=ok))
    ctx.messages.append(_tool_message(call.id, outcome.result))
    if outcome.media_part is not None:
        # The tool message above stays a plain string (the wire-safe
        # convention); the media itself rides a follow-up user parts message.
        ctx.messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[{call.name}] {outcome.result}"},
                    outcome.media_part,
                ],
            }
        )
    _emit_progress(ctx, step_index, call.name, arguments, ok=ok)
    _presence_boundary(ctx)

    _fire_hooks(ctx, event=EVENT_POST_TOOL, tool=call.name, arguments=arguments)

    if not outcome.finished:
        return False
    _apply_finish(ctx.result, outcome)
    return True


def _run_tool_calls(ctx: _Work, calls: list[ToolCall]) -> bool:
    """Run every call in one model turn; return whether any of them finished.

    A finish does *not* cancel the rest of the turn — the remaining calls in the
    same response still run, and the loop exits once the turn completes.
    """
    finished = False
    for call in calls:
        if _run_tool_call(ctx, call):
            finished = True
    return finished


# ── completion with bounded degradation ───────────────────────────────────────


def _window_in_place(ctx: _Work, budget: int) -> None:
    """Trim the running history in place to *budget* tokens (head + tail kept).

    Mutating in place keeps the trim across turns — dropping old context is the
    intent, not an accident.
    """
    ctx.messages[:] = window_messages(ctx.messages, budget, ctx.controls.count_tokens)


def _shrink_for_retry(ctx: _Work, effective: int) -> Optional[int]:
    """Shrink one step and re-window; ``None`` at the floor.

    Each retry strictly shrinks the budget AND must reduce the message count.
    ``None`` means neither can shrink further, so retrying cannot help — this
    pairing is what guarantees the reactive ladder terminates.
    """
    shrunk = max(1, int(effective * _OVERFLOW_SHRINK_FACTOR))
    before = len(ctx.messages)
    _window_in_place(ctx, shrunk)
    if shrunk >= effective and len(ctx.messages) >= before:
        return None
    return shrunk


def _flatten_on_media_rejection(ctx: _Work, exc: Exception) -> bool:
    """Flatten every parts message and record the drop after a media refusal.

    Returns ``True`` when a retry should happen — the error named a media
    refusal AND at least one parts message existed to flatten, so the retry is
    structurally different from the attempt that failed. A text-only served
    model rejects an image part outright rather than ignoring it; the run
    continues text-only with the attachments recorded ``dropped``, instead of
    hard-failing on media the model was never able to take.
    """
    if not is_media_rejection(str(exc)):
        return False
    had_parts = False
    for i, message in enumerate(ctx.messages):
        if isinstance(message.get("content"), list):
            ctx.messages[i] = dict(message, content=flatten_parts(message["content"]))
            had_parts = True
    if not had_parts:
        return False
    if ctx.task.attachments and ctx.result.media is None:
        ctx.result.media = {
            "attachments": [
                {"path": str(a.get("path", "?")), "status": "dropped"}
                for a in ctx.task.attachments
                if isinstance(a, dict)
            ]
        }
    _degrade(ctx, DEGRADED_MEDIA_REJECTED, f"{exc}")
    return True


def _classify_complete_error(
    ctx: _Work, exc: Exception, *, windowed: bool, effective: int, retries_left: int
) -> tuple[int, int]:
    """Decide the fate of a ``complete`` failure the flatten path did not retry.

    Called from inside the ``except`` block in :func:`_complete_with_degradation`
    — every ``raise`` here is bare and re-raises the exception already being
    handled by that caller, per Python's active-exception rule, so the original
    traceback and exception object survive unchanged.

    Returns the ``(effective, retries_left)`` pair to retry with. Every other
    case degrades (where applicable) and raises: no budget in play, a
    non-degradable error, the retry cap exhausted, or the window floor reached.
    This is the second of the two counters :func:`_complete_with_degradation`'s
    docstring promises never grows — it only ever shrinks or the call raises.
    """
    if not windowed:
        raise
    if classify_degradable(str(exc)) is None:
        raise  # non-degradable errors are never retried
    if retries_left <= 0:
        _degrade(ctx, DEGRADED_OVERFLOW_EXHAUSTED, f"retry cap reached: {exc}")
        raise
    shrunk = _shrink_for_retry(ctx, effective)
    if shrunk is None:
        _degrade(ctx, DEGRADED_OVERFLOW_EXHAUSTED, f"window floor reached: {exc}")
        raise
    _degrade(
        ctx,
        DEGRADED_CONTEXT_OVERFLOW,
        f"{classify_degradable(str(exc))}: window {effective} -> {shrunk}",
    )
    return shrunk, retries_left - 1


def _complete_with_degradation(ctx: _Work, *, phase: str = _PHASE_THINKING) -> ModelResponse:
    """Window the history, call ``complete``, and degrade on a degradable error.

    With no positive ``context_budget`` this is a thin pass-through: no
    windowing, ``complete`` is called once, and whatever it raises propagates —
    with ONE exception, the media-rejection flatten, which must not depend on
    the budget feature being on.

    With a budget: the history is windowed before the call, and a degradable
    error (a context overflow or a request timeout) shrinks the budget and
    retries. Every attempt either returns, raises, or strictly decrements one of
    two counters that are never incremented — so the ladder always terminates,
    and every rung it descends is recorded on the degradation ledger.
    """
    _emit_phase(ctx, phase)
    budget = ctx.controls.context_budget
    windowed = isinstance(budget, int) and budget > 0
    effective = int(budget) if windowed else 0
    if windowed:
        _window_in_place(ctx, effective)

    flattens_left = 1
    retries_left = max(0, ctx.controls.max_overflow_retries) if windowed else 0
    while True:
        try:
            return ctx.complete(ctx.messages)
        except Exception as exc:  # classified below, never swallowed
            if flattens_left > 0 and _flatten_on_media_rejection(ctx, exc):
                flattens_left -= 1
                continue
            effective, retries_left = _classify_complete_error(
                ctx, exc, windowed=windowed, effective=effective, retries_left=retries_left
            )
