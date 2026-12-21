"""The runs lane's stop side and the tool notes (moved from :mod:`embodiment.runs.lane`)."""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from embodiment.runs.client import ClientError, CoreRefused
from embodiment.runs.follow import code_of
from embodiment.runs.lane.common import (
    _CORE_BUSY,
    _NO_ANSWER,
    CANCEL_PENDING,
    CANCEL_REFUSALS,
    CANCEL_SENT,
    CANCELS,
    DEGRADED_CALL_FAULT,
    DEGRADED_CANCEL,
    DEGRADED_TOOL_REFUSED,
    REFUSE_CORE,
    REFUSE_NO_RUN,
    REFUSE_TIMEOUT,
    REFUSE_UNAVAILABLE,
    TURN_SENT,
    TURN_STARTED,
    CoreCall,
    _answer_in,
)
from embodiment.runs.naming import run_token
from embodiment.runs.tool import TurnRef


class _LaneStop:
    """The stop (cancel) of a run, and what the run tools note in a turn."""

    # -- stop (the turn thread) ----------------------------------------------------------
    def _target(self, run_id: Optional[str], turn: TurnRef) -> Optional[Any]:
        runs = self.book.unfinished()
        if run_id is not None:
            return next((r for r in runs if r.run_id == run_id), None)
        mine = [r for r in runs if r.conversation_id == turn.conversation_id]
        return mine[-1] if mine else None

    def _pending_key(self, turn: TurnRef) -> Optional[str]:
        """This conversation's latest submit that has no answer yet."""
        mine = [
            r.key for r in self.book.pending_submits() if r.conversation_id == turn.conversation_id
        ]
        return mine[-1] if mine else None

    def _bounded(self, budget: Optional[float]) -> float:
        return self._submit_deadline if budget is None else min(self._submit_deadline, budget)

    def can_stop(self, run_id: Optional[str], turn: TurnRef) -> bool:
        """Is there a run to stop: the named unfinished run, or this conversation's latest
        unfinished run or not-yet-confirmed submit?"""
        if self._target(run_id, turn) is not None:
            return True
        return run_id is None and self._pending_key(turn) is not None

    def cancel(self, run_id: Optional[str], turn: TurnRef, budget: Optional[float] = None) -> str:
        """Cancel a run with its token, within :data:`SUBMIT_DEADLINE_S`; a stop said while
        the submit is pending is sent when the run arrives."""
        run = self._target(run_id, turn)
        if run is None or not run.run_id:
            return self._cancel_pending(run_id, turn)
        box: list[Any] = []
        worker = threading.Thread(
            target=self._send_cancel, args=(run, box), name="embodiment-runs-cancel"
        )
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._bounded(budget))
        answer = _answer_in(box)  # the worker thread fills the box
        if answer is _NO_ANSWER:
            self._count(CANCEL_REFUSALS, REFUSE_TIMEOUT)
            self._record(DEGRADED_CANCEL, f"no answer within {self._submit_deadline} s")
            return f"{REFUSE_TIMEOUT}: the stop was sent but not confirmed. Say so briefly."
        if isinstance(answer, CoreRefused):
            code = code_of(answer)
            self._count(CANCEL_REFUSALS, REFUSE_CORE)
            self._record(DEGRADED_CANCEL, f"cancel {run.run_id}: {code}")
            return f"{REFUSE_CORE} ({code}): the run was not stopped. Say so briefly."
        if isinstance(answer, BaseException):
            # the core did not answer: it refused nothing (review of t18, finding 2)
            self._count(CANCEL_REFUSALS, REFUSE_UNAVAILABLE)
            self._record(DEGRADED_CANCEL, f"cancel {run.run_id}: {_CORE_BUSY}")
            return (
                f"{REFUSE_UNAVAILABLE}: the control plane is not answering, so the run was "
                "not stopped. Say so briefly."
            )
        self._count(CANCELS)
        self._log("runs-cancel", run_id=run.run_id)
        return (
            f"{CANCEL_SENT} {run_token(run.run_id)}: the run is being stopped. Say so in one "
            "sentence."
        )

    def _cancel_pending(self, run_id: Optional[str], turn: TurnRef) -> str:
        key = self._pending_key(turn) if run_id is None else None
        if key is None:
            return self.nothing_to_stop()
        with self._lock:
            self._stop_wanted.add(key)
        self._log("runs-cancel-pending", key=key)
        return (
            f"{CANCEL_PENDING}: the run is not confirmed yet; it is stopped as soon as it "
            "is. Say so in one sentence."
        )

    def _send_cancel(self, run: Any, box: list[Any]) -> None:
        """Cancel with the run's token; a run whose token never came back (a resend that
        the core replayed) is cancelled as the socket's owner, which the run records."""
        token = self.book.token(run.run_id)
        options = {"reason": "the operator said stop", "idempotency_key": f"{run.key}-cancel"}
        try:
            if token:
                box.append(self._sender.cancel(run.run_id, run_token=token, **options))
            else:
                box.append(self._sender.cancel(run.run_id, without_token=True, **options))
        except (ClientError, ValueError, OSError) as exc:
            box.append(exc)

    # -- for the run controls (t16) ------------------------------------------------------
    @property
    def deadline(self) -> float:
        """The longest a turn or a route waits for the core (the submit's deadline)."""
        return self._submit_deadline

    def publish_event(self, kind: str, data: dict[str, Any]) -> None:
        """Publish a bus event through the daemon's hook (local-only kinds)."""
        self._publish(kind, data)

    def note_tool(
        self, started: bool, sent: bool, refused: Optional[str] = None, turn: Any = None
    ) -> None:
        """A run tool was called in a turn: counted, whether it started or sent, and the
        code of a refusal: counted by code and recorded as one line with the tool's name
        and the code only (:meth:`note_refusal`).

        This thread also keeps a record of the *turn* (any value naming it): what acted in
        it and its last refusal (:meth:`turn_outcome`), so a reply after a refused call
        never denies a run another call of the same turn started (review of t18, finding
        3). A call in another turn than the one recorded starts the record again."""
        with self._lock:
            self._tool_calls += 1
            self._tool_started += int(started)
            self._tool_sent += int(sent)
        self._here.last = refused
        if getattr(self._here, "turn", None) != turn or not hasattr(self._here, "acted"):
            self._here.turn, self._here.acted, self._here.turn_refused = turn, (), None
        for kind, did in ((TURN_STARTED, started), (TURN_SENT, sent)):
            if did and kind not in self._here.acted:
                self._here.acted = (*self._here.acted, kind)
        if refused is not None:
            self._here.turn_refused = refused

    def turn_outcome(self) -> tuple[tuple[str, ...], Optional[str]]:
        """This thread's current turn: what its run tools did (:data:`TURN_STARTED`,
        :data:`TURN_SENT`, in the order first done) and its last refusal's code."""
        return getattr(self._here, "acted", ()), getattr(self._here, "turn_refused", None)

    def run_tool_called(self, turn: Any) -> bool:
        """Whether a run tool was called on this thread in *turn* (acted, refused or
        neither): the run-claim check reads a reply only when none was
        (:mod:`embodiment.runs.claims`)."""
        return hasattr(self._here, "acted") and getattr(self._here, "turn", None) == turn

    def begin_tool(self) -> None:
        """A run tool call starts on this thread: nothing recorded for it yet."""
        self._here.recorded = False

    def note_refusal(self, tool: str, code: str) -> None:
        """One refused run tool call: counted by code; and one ledger line with the tool and
        the code only, unless its own path (the gate, the guard, the submit) already
        recorded one for this call: one line per refused call, never two."""
        with self._lock:
            self._tool_refusals[code] = self._tool_refusals.get(code, 0) + 1
        if not getattr(self._here, "recorded", False):
            self._record(DEGRADED_TOOL_REFUSED, f"{tool}: {code}")

    def last_tool_code(self) -> Optional[str]:
        """The code of this thread's last run tool call when it was refused, else ``None``."""
        return getattr(self._here, "last", None)

    def tool_counts(self) -> tuple[int, int, int]:
        """Run tool calls, the runs they started, the stops, steers and answers they sent."""
        with self._lock:
            return self._tool_calls, self._tool_started, self._tool_sent

    def nothing_to_stop(self) -> str:
        """The refusal for a stop with no run to stop: counted, nothing sent."""
        self._count(CANCEL_REFUSALS, REFUSE_NO_RUN)
        return f"{REFUSE_NO_RUN}: there is no unfinished run to stop. Say so briefly."

    def call_core(self, call: Callable[[Any], Any], *, reader: bool = False) -> CoreCall:
        """Run ``call(client)`` on a thread of its own and wait at most :attr:`deadline`.

        ``reader`` picks the short-timeout client (reads); else the sender's (a keyed
        request that retries itself). A raised client error is returned, never raised;
        a call past the deadline is abandoned and reported as ``timed_out``; anything else
        it raises is returned at once as a ``fault`` and recorded."""
        box: list[CoreCall] = []

        def work() -> None:
            try:
                box.append(CoreCall(value=call(self._reader if reader else self._sender)))
            except (ClientError, ValueError, OSError) as exc:
                box.append(CoreCall(error=exc))
            except Exception as exc:  # noqa: BLE001  # a fault is returned, never a false timeout
                box.append(CoreCall(error=exc, fault=True))
                self._record(DEGRADED_CALL_FAULT, type(exc).__name__)

        worker = threading.Thread(target=work, name="embodiment-runs-control")
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._submit_deadline)
        return box[0] if box else CoreCall(timed_out=True)
