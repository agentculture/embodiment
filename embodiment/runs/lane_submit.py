"""The runs lane's submit and resend side (moved from :mod:`embodiment.runs.lane`)."""

from __future__ import annotations

import threading
import uuid
from typing import Any, Optional

from embodiment.runs.client import BadAnswer, ClientError, CoreRefused, CoreUnavailable
from embodiment.runs.follow import RUN_RETRY_S, code_of
from embodiment.runs.lane_common import (
    _CORE_BUSY,
    ABANDONED,
    CALLER_REF_SCHEME,
    CANCEL_REFUSALS,
    CANCELS,
    DEGRADED_BOOK,
    DEGRADED_CANCEL,
    DEGRADED_RESEND_REFUSED,
    DEGRADED_SUBMIT_REFUSED,
    DEGRADED_SUBMIT_TIMEOUT,
    DEGRADED_SUBMIT_UNAVAILABLE,
    DEGRADED_SUBMIT_UNCONFIRMED,
    HARNESS,
    KEPT,
    REFUSE_BOOK,
    REFUSE_CORE,
    REFUSE_TIMEOUT,
    REFUSE_UNAVAILABLE,
    REFUSE_UNCONFIRMED,
    REPO,
    REQUEST_FIELDS,
    STARTED,
    SUBMIT_REFUSALS,
    TASK,
    TURN,
    UNCONFIRMED,
    _Pending,
    maybe_taken,
)
from embodiment.runs.naming import run_token
from embodiment.runs.tool import TurnRef


class _LaneSubmit:
    """The submit, the late answer and the resend of a plan."""

    def _kept(self, key: str, submission: Any) -> Optional[str]:
        """The core answered a submit: keep the run and its token. The run id, or None."""
        run_id = submission.run.get("id") if isinstance(submission.run, dict) else None
        if not isinstance(run_id, str) or not run_id:
            self.book.abandon(key)
            return None
        token = submission.run_token
        if token:
            self._add_secret(token)  # before anything else could carry it (c75)
        saved = self.book.record_submitted(key, run_id, token)
        if not saved.ok:
            self._record(DEGRADED_BOOK, f"record_submitted: {saved.refusal} ({run_id})")
        run = self.book.by_key(key)
        self._run_event(run_id, "started", run.conversation_id if run else "")
        self._log("runs-submitted", run_id=run_id)
        with self._lock:
            wanted = key in self._stop_wanted
            self._stop_wanted.discard(key)
        if wanted and run is not None:
            self._stop_now(run)
        return run_id

    def _stop_now(self, run: Any) -> None:
        """A stop the operator said while this run's submit was pending (S4)."""
        box: list[Any] = []
        self._send_cancel(run, box)
        if box and not isinstance(box[0], BaseException):
            self._count(CANCELS)
            self._log("runs-cancel", run_id=run.run_id)
            return
        code = code_of(box[0]) if box and isinstance(box[0], CoreRefused) else _CORE_BUSY
        self._count(CANCEL_REFUSALS, REFUSE_CORE)
        self._record(DEGRADED_CANCEL, f"cancel {run.run_id} (said while pending): {code}")

    # -- submit: one path for the turn's send and the lane's resend ----------------------
    def _dispatch(
        self,
        pending: _Pending,
        request: dict[str, str],
        turn: TurnRef,
        deadline: Optional[float] = None,
    ) -> None:
        """Send the submit on its own thread; wait at most the deadline."""
        worker = threading.Thread(
            target=self._send, args=(pending, request, turn), name="embodiment-runs-submit"
        )
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._submit_deadline if deadline is None else deadline)
        with self._lock:
            pending.gave_up = not pending.done

    def _send(self, pending: _Pending, request: dict[str, str], turn: TurnRef) -> None:
        """The submit itself; settles here when the caller stopped waiting."""
        try:
            result: Any = self._submit_request(pending.key, request, turn)
        except (ClientError, ValueError, OSError) as exc:
            result = exc
        with self._lock:
            pending.result = result
            pending.done = True
            late = pending.gave_up
        if late:
            self._settle(pending)
            self._after_late(pending)

    def _settle(self, pending: _Pending) -> None:
        """Keep the run, keep the plan for a resend, or abandon it; the key leaves the
        set in flight either way."""
        result = pending.result
        if not isinstance(result, BaseException):
            pending.run_id = self._kept(pending.key, result)
            pending.outcome = KEPT if pending.run_id else ABANDONED
        elif maybe_taken(result) or (pending.resend and isinstance(result, CoreUnavailable)):
            pending.outcome = UNCONFIRMED  # a resend's core that is down keeps it too
        else:
            self.book.abandon(pending.key)
            pending.outcome = ABANDONED
        with self._lock:
            self._inflight.discard(pending.key)

    def _after_late(self, pending: _Pending) -> None:
        if pending.resend:
            self._resent(pending)
        elif pending.outcome == KEPT:
            self._count("late_submits")
        elif pending.outcome == UNCONFIRMED:
            self._unconfirmed(pending)

    def _unconfirmed(self, pending: _Pending) -> None:
        self._record(
            DEGRADED_SUBMIT_UNCONFIRMED,
            f"key {pending.key}: {type(pending.result).__name__}; kept for a resend",
        )

    def submit(
        self, task: str, repo: str, harness: str, turn: TurnRef, budget: Optional[float] = None
    ) -> str:
        """Submit a run within :data:`SUBMIT_DEADLINE_S`, or within *budget* when the gate
        already spent part of it; a sentence or a refusal code."""
        started = self._monotonic()
        key = f"gwen-{uuid.uuid4().hex}"
        with self._lock:
            self._inflight.add(key)
        request = {TASK: task, REPO: repo, HARNESS: harness, TURN: turn.turn_id}
        planned = self.book.plan(turn.conversation_id, key, request)
        if not planned.ok:
            with self._lock:
                self._inflight.discard(key)
            self._count(SUBMIT_REFUSALS, REFUSE_BOOK)
            self._record(DEGRADED_BOOK, f"plan: {planned.refusal}")
            return f"{REFUSE_BOOK}: the run book could not be written; nothing was sent."
        pending = _Pending(key)
        self._dispatch(pending, request, turn, self._bounded(budget))
        elapsed = round(self._monotonic() - started, 3)
        with self._lock:
            self._last_submit_s = elapsed
        self._log("runs-submit", elapsed_s=elapsed, done=not pending.gave_up)
        if pending.gave_up:
            self._count("submit_timeouts", REFUSE_TIMEOUT)
            self._record(DEGRADED_SUBMIT_TIMEOUT, f"no answer within {self._submit_deadline} s")
            return (
                f"{REFUSE_TIMEOUT}: the control plane did not answer in time, so the run is "
                "not confirmed and may still start. Say so in one short sentence."
            )
        self._settle(pending)
        return self._answer(pending, harness)

    def _answer(self, pending: _Pending, harness: str) -> str:
        """The turn's answer for a submit that came back in time."""
        if pending.outcome == KEPT:
            self._count("submits")
            return (
                f"{STARTED} {run_token(pending.run_id)}: the run is queued on {harness}. Tell "
                "the user in one short sentence what you started; its result will arrive later."
            )
        if pending.outcome == UNCONFIRMED:
            self._count(SUBMIT_REFUSALS, REFUSE_UNCONFIRMED)
            self._unconfirmed(pending)
            return (
                f"{REFUSE_UNCONFIRMED}: the control plane's answer was lost, so the run is not "
                "confirmed; it is sent again with the same key and may still start. Say so in "
                "one short sentence."
            )
        result = pending.result
        return self._submit_failed(result if isinstance(result, BaseException) else BadAnswer())

    def _submit_failed(self, exc: BaseException) -> str:
        if isinstance(exc, CoreRefused):
            code = code_of(exc)
            self._count(SUBMIT_REFUSALS, REFUSE_CORE)
            self._record(DEGRADED_SUBMIT_REFUSED, f"the core refused the submit: {code}")
            return f"{REFUSE_CORE} ({code}): the run was not started. Say so in one short sentence."
        self._count(SUBMIT_REFUSALS, REFUSE_UNAVAILABLE)
        self._record(DEGRADED_SUBMIT_UNAVAILABLE, f"submit: {type(exc).__name__}")
        return (
            f"{REFUSE_UNAVAILABLE}: the control plane is not answering, so the run was not "
            "started. Say so in one short sentence."
        )

    def _resend(self) -> int:
        """Send again, with the same key and body, each plan no turn is sending. The book is
        read first and the set in flight checked per key under the lock, so a turn that
        plans meanwhile is never sent twice. How many the core answered."""
        answered = 0
        for run in self.book.pending_submits():
            if self._stop.is_set():
                break
            with self._lock:
                if run.key in self._inflight or self._monotonic() < self._resend_after.get(
                    run.key, 0.0
                ):
                    continue
                self._inflight.add(run.key)
            answered += int(self._resend_one(run))
        return answered

    def _resend_one(self, run: Any) -> bool:
        """Resend one plan; True when the core answered it."""
        request = run.request or {}
        if not all(request.get(k) for k in REQUEST_FIELDS):
            with self._lock:
                self._inflight.discard(run.key)
            self.book.abandon(run.key)
            self._record(DEGRADED_RESEND_REFUSED, f"key {run.key}: no request to resend")
            return False
        turn = TurnRef(run.conversation_id, request.get(TURN) or run.key, "")
        pending = _Pending(run.key, resend=True)
        self._dispatch(pending, request, turn)  # bounded: the lane stops within its slice
        if pending.gave_up:
            return False  # it settles on its own thread; the key stays in flight until then
        self._settle(pending)
        self._resent(pending)
        if isinstance(pending.result, CoreUnavailable):
            raise pending.result  # the core is down: the round ends and pauses
        return True

    def _resent(self, pending: _Pending) -> None:
        """Count a resend, pause a plan whose answer was lost again, record a refusal."""
        if pending.outcome == KEPT:
            self._count("resends")
            with self._lock:
                self._resend_after.pop(pending.key, None)
        elif pending.outcome == UNCONFIRMED:
            with self._lock:
                first = pending.key not in self._resend_after
                self._resend_after[pending.key] = self._monotonic() + RUN_RETRY_S
            if first and not isinstance(pending.result, CoreUnavailable):
                self._unconfirmed(pending)
        else:
            code = code_of(pending.result) if isinstance(pending.result, CoreRefused) else "other"
            self._record(DEGRADED_RESEND_REFUSED, f"key {pending.key}: the core refused it: {code}")

    def _submit_request(self, key: str, request: dict[str, str], turn: TurnRef) -> Any:
        """The one submit body, first send and resend alike (same key, same body)."""
        return self._sender.submit(
            self.config.agent_id,
            request[HARNESS],
            request[REPO],
            request[TASK],
            idempotency_key=key,
            caller_ref={
                "scheme": CALLER_REF_SCHEME,
                "values": {"conversation": turn.conversation_id, "turn": turn.turn_id},
            },
        )
