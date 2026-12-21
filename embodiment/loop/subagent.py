"""The loop's subagent binding (moved unchanged from `loop`)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional, cast

from embodiment.contract import SubResult, ToolCall
from embodiment.loop.constants import DEGRADED_SPAWN_FAILED, DEGRADED_SPAWN_UNAVAILABLE
from embodiment.loop.seams import ToolOutcome
from embodiment.loop.work import _degrade, _observe, _Work
from embodiment.subagent import (
    NO_SPAWNS,
    SPAWN_FAILED,
    SPAWN_GRANTED,
    SPAWN_REFUSED_ALLOWANCE,
    SPAWN_REFUSED_BUDGET,
    SPAWN_REFUSED_SEAM,
    SpawnRecord,
    SpawnRequest,
    SubagentCall,
    SubagentResult,
    as_count,
    attenuate,
    child_call,
)

# ── the subagent binding ──────────────────────────────────────────────────────


def _turns_spent(ctx: _Work) -> int:
    """Model turns this drive is accountable for — its OWN plus its children's.

    The single number every budget check reads, which is what makes a child's
    turns draw from the parent's ``max_steps`` rather than from thin air. The
    two halves stay separate on the artifact (``stats.model_turns`` is honestly
    this drive's own completions); only the *bound* sums them.
    """
    return ctx.result.stats.model_turns + ctx.child_turns


def _turns_available(ctx: _Work) -> int:
    """What is left of the turn loop's budget — what a child may borrow.

    Measured against ``reading_budget``, not ``turn_budget``, so lending to a
    child can never eat the turn held back for the forced final synthesis.
    """
    return ctx.reading_budget - _turns_spent(ctx)


def _record_spawn(ctx: _Work, call: ToolCall, outcome: str, **extra: Any) -> SpawnRecord:
    """Append one spawn attempt to the drive's own accounting and observe it."""
    record = SpawnRecord(
        outcome=outcome,
        tool=call.name,
        step_index=len(ctx.result.steps),
        parent_task_id=ctx.task.id,
        **extra,
    )
    ctx.spawns.append(record)
    _observe(ctx, "spawn", outcome, **record.to_dict())
    return record


def _spawn_note(record: SpawnRecord, sub: Optional[SubResult]) -> str:
    """The one line the acting model reads about what its delegation did.

    A refusal has to reach the model as text, not only as a ledger entry: a
    model whose delegation quietly did nothing will sit there waiting for work
    that is never coming.
    """
    if record.outcome != SPAWN_GRANTED:
        return f"[subagent not run — {record.outcome}: {record.reason}]"
    if sub is None:
        return (
            f"[subagent {record.child_task_id}] ran for {record.model_turns} model turn(s) "
            "and reported no result"
        )
    return f"[subagent {sub.task_id}] {sub.status}: {sub.summary}"


def _with_note(outcome: ToolOutcome, note: str) -> ToolOutcome:
    """Fold the delegation note into the tool result, and clear the request.

    ``spawn=None`` on the returned outcome is deliberate: the request has been
    honored or refused exactly once, and nothing downstream can act on it twice.
    """
    text = f"{outcome.result}\n\n{note}" if outcome.result else note
    # `dataclasses.replace` is typed as returning `DataclassInstance`, which
    # loses the concrete type for callers and for static analysis.
    return cast(ToolOutcome, replace(outcome, result=text, spawn=None))


def _stamp_sub_result(
    ctx: _Work, child: SubagentCall, reply: SubagentResult
) -> Optional[SubResult]:
    """Record the child's artifact under its lineage; ``None`` when it has none.

    ``parent`` is stamped from the *parent's* own task id rather than trusted
    from the seam — the loop minted this child, so it is the one surface that
    knows the lineage structurally (``SubResult.parent``'s own contract).
    """
    sub = reply.sub_result
    if sub is None:
        return None
    if not isinstance(sub, SubResult):
        _degrade(
            ctx,
            DEGRADED_SPAWN_FAILED,
            f"child {child.task.id}: sub_result was {type(sub).__name__}, not a SubResult",
        )
        return None
    stamped = cast(
        SubResult,
        replace(sub, role=sub.role if sub.role is not None else child.role, parent=ctx.task.id),
    )
    ctx.result.sub_results.append(stamped)
    return stamped


def _charge_child(ctx: _Work, child: SubagentCall, reply: SubagentResult) -> int:
    """Charge the child's turns to the parent's budget; report an overspend.

    The claim is charged VERBATIM, even when it exceeds the grant. Clamping it
    would make ``max_steps`` quietly mean less than it says the moment a seam
    ignored its budget — the parent would keep driving on turns that were
    already spent. An overspend is a recorded degradation instead.
    """
    spent = as_count(reply.model_turns)
    ctx.child_turns = ctx.child_turns + spent
    if spent > child.max_steps:
        _degrade(
            ctx,
            DEGRADED_SPAWN_FAILED,
            f"child {child.task.id} spent {spent} model turn(s) of a "
            f"{child.max_steps}-turn grant; the overspend is charged to the parent",
        )
    return spent


def _run_child(
    ctx: _Work,
    call: ToolCall,
    outcome: ToolOutcome,
    request: SpawnRequest,
    child: SubagentCall,
) -> tuple[ToolOutcome, bool]:
    """Hand the attenuated child to the injected seam and account for it.

    A seam that raises does NOT abort the drive: the delegation failed, so it
    costs one self-correcting step with the failure fed back to the model,
    exactly as a :class:`ToolError` does. A child taking the parent down with it
    would be a fourth way out of the loop wearing a different hat.

    Only reached with a seam wired: :func:`_delegate` turns an unwired host away
    before minting anything, so no record here can claim an allowance was handed
    to a child that never existed.
    """
    seam = ctx.subagent
    shared = {
        "role": child.role,
        "child_task_id": child.task.id,
        "allowance_requested": request.allowance,
        "allowance_granted": child.allowance,
        "steps_granted": child.max_steps,
    }
    try:
        reply = seam(child) if seam is not None else None
    except Exception as exc:  # noqa: BLE001  # a failed child never aborts its parent
        reason = f"{type(exc).__name__}: {exc}"
        record = _record_spawn(ctx, call, SPAWN_FAILED, reason=reason, **shared)
        _degrade(ctx, DEGRADED_SPAWN_FAILED, f"child {child.task.id}: {reason}")
        return _with_note(outcome, _spawn_note(record, None)), False
    if reply is None:
        reason = "the subagent seam declined to run the child"
        record = _record_spawn(ctx, call, SPAWN_REFUSED_SEAM, reason=reason, **shared)
        _degrade(ctx, DEGRADED_SPAWN_UNAVAILABLE, f"child {child.task.id}: {reason}")
        return _with_note(outcome, _spawn_note(record, None)), False
    if not isinstance(reply, SubagentResult):
        reason = f"the subagent seam returned {type(reply).__name__}, not a SubagentResult"
        record = _record_spawn(ctx, call, SPAWN_FAILED, reason=reason, **shared)
        _degrade(ctx, DEGRADED_SPAWN_FAILED, f"child {child.task.id}: {reason}")
        return _with_note(outcome, _spawn_note(record, None)), False

    spent = _charge_child(ctx, child, reply)
    sub = _stamp_sub_result(ctx, child, reply)
    record = _record_spawn(
        ctx,
        call,
        SPAWN_GRANTED,
        model_turns=spent,
        exit_reason=reply.exit_reason,
        degradations=tuple(reply.degradations or ()),
        **shared,
    )
    return _with_note(outcome, reply.result or _spawn_note(record, sub)), True


def _delegate(ctx: _Work, call: ToolCall, outcome: ToolOutcome) -> tuple[ToolOutcome, bool]:
    """Resolve a delegation the executor asked for; return ``(outcome, step_ok)``.

    With no :attr:`ToolOutcome.spawn` this returns the SAME object and ``True``
    before touching anything — the spawn-free path allocates nothing, records
    nothing, and is byte-identical to a loop with no subagent seam (pinned by a
    golden transcript in ``tests/test_subagent.py``).

    Three gates, in this order, and NOTHING is minted until all three pass:

    * **allowance** — a drive at :data:`~embodiment.subagent.NO_SPAWNS` cannot
      spawn, which is what terminates recursion;
    * **budget** — a parent with no turns left has none to lend;
    * **the seam** — an unwired host is turned away here rather than inside
      :func:`_run_child`, so no record ever claims an allowance was granted to
      a child that was never built.

    The first two are the design working rather than failures, so neither
    records a degradation — the same reason a clean ``budget`` exit records
    none. The third does: a tool asked for help that nothing was there to give.

    The parent's allowance is decremented at the moment the child is MINTED,
    not when it succeeds: an attempt that reached a wired seam spends a spawn
    either way, so the count can only ever fall and a flaky seam cannot retry
    its way past the bound.
    """
    request = outcome.spawn
    if request is None:
        return outcome, True
    if not isinstance(request, SpawnRequest):
        # The executor is injected host code, so `spawn` can be any object. It
        # used to be dereferenced straight away, and a malformed value raised
        # AttributeError out of the loop as `LoopAborted` — a FOURTH way out,
        # contradicting this module's own contract that a refused or failed
        # spawn costs one self-correcting step exactly as a ToolError does.
        reason = f"a tool set spawn to {type(request).__name__}, not a SpawnRequest"
        record = _record_spawn(
            ctx,
            call,
            SPAWN_REFUSED_SEAM,
            reason=reason,
            role=None,
            allowance_requested=None,
        )
        _degrade(ctx, DEGRADED_SPAWN_UNAVAILABLE, f"{call.name}: {reason}")
        return _with_note(outcome, _spawn_note(record, None)), False
    common = {"role": request.role, "allowance_requested": request.allowance}
    if ctx.allowance <= NO_SPAWNS:
        record = _record_spawn(
            ctx,
            call,
            SPAWN_REFUSED_ALLOWANCE,
            reason="this drive's spawn allowance is exhausted",
            **common,
        )
        return _with_note(outcome, _spawn_note(record, None)), False
    available = _turns_available(ctx)
    if available <= 0:
        record = _record_spawn(
            ctx,
            call,
            SPAWN_REFUSED_BUDGET,
            reason="no model turns remain in the parent's budget to lend",
            **common,
        )
        return _with_note(outcome, _spawn_note(record, None)), False
    if ctx.subagent is None:
        reason = "a tool asked to delegate and no SubagentFn is wired"
        record = _record_spawn(ctx, call, SPAWN_REFUSED_SEAM, reason=reason, **common)
        _degrade(ctx, DEGRADED_SPAWN_UNAVAILABLE, f"{call.name}: {reason}")
        return _with_note(outcome, _spawn_note(record, None)), False
    child = child_call(
        request,
        parent_allowance=ctx.allowance,
        parent_task_id=ctx.task.id,
        parent_lineage=ctx.lineage,
        turns_available=available,
    )
    ctx.allowance = attenuate(ctx.allowance)
    return _run_child(ctx, call, outcome, request, child)
