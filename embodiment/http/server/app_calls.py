"""The dashboard server's bounded calls into the controls."""

from __future__ import annotations

from concurrent.futures import Future, wait
from typing import Any, Callable, Optional

from embodiment.http.server.codes import (
    CONTROL_BUSY_CODE,
    CONTROL_FAILED_CODE,
    CONTROL_TIMEOUT_CODE,
    CONTROL_UNBOUND_CODE,
)
from embodiment.http.server.types import ControlOutcome, _Lane
from embodiment.http.server.util import _safe_token
from embodiment.safe_reason import describe_exception


class _DashboardCalls:
    """The control and text lanes: a call on a deadline the caller does not have to trust."""

    def call_control(
        self,
        label: str,
        action: Optional[Callable[..., Any]],
        *args: Any,
        timeout_s: Optional[float] = None,
    ) -> ControlOutcome:
        """Run *action* under :attr:`ServerConfig.control_timeout_s`. Never raises.

        The contract ``Controls`` states — "none of them may block" — is
        enforced here rather than trusted. The callable runs on the control
        pool; the caller waits the deadline and then answers without it. An
        overrunning callable is **abandoned, not cancelled**: Python cannot
        kill a running thread, so it keeps its pool slot until it returns on
        its own, which is exactly why the outstanding count is bounded and why
        exhausting it is its own recorded refusal rather than a slow leak
        nobody sees.

        Four refusals, each naming the fault a host would look for:
        :data:`CONTROL_UNBOUND_CODE` (t15 has not bound it),
        :data:`CONTROL_BUSY_CODE` (too many outstanding),
        :data:`CONTROL_TIMEOUT_CODE` (it did not answer in time) and
        :data:`CONTROL_FAILED_CODE` (it raised).
        """
        return self._call_on(self._control_lane, label, action, args, timeout_s)

    def call_text(
        self,
        label: str,
        action: Optional[Callable[..., Any]],
        *args: Any,
        timeout_s: Optional[float] = None,
        hand_off: bool = False,
    ) -> ControlOutcome:
        """:meth:`call_control` for the text routes, on their OWN bounded pool.

        Same four refusals with the same codes and shapes; only the pool and its
        outstanding bound (:data:`MAX_TEXT_INFLIGHT`) differ, so a saturated
        text pool answers busy without costing the mute or stop a worker.
        With *hand_off* the call's result is kept elsewhere (a named chat, d4), so
        running past *timeout_s* is a ``202`` hand-off, counted, not a timeout.
        """
        return self._call_on(self._text_lane, label, action, args, timeout_s, hand_off)

    def _call_on(
        self,
        lane: _Lane,
        label: str,
        action: Optional[Callable[..., Any]],
        args: tuple[Any, ...],
        timeout_s: Optional[float],
        hand_off: bool = False,
    ) -> ControlOutcome:
        if action is None:
            self._degrade(CONTROL_UNBOUND_CODE, f"{_safe_token(label)} is not bound")
            return ControlOutcome(
                ok=False,
                result={},
                status=503,
                code=CONTROL_UNBOUND_CODE,
                message="this control is not bound to a running daemon yet",
            )
        if not self._admit(lane):
            self._degrade(
                CONTROL_BUSY_CODE,
                f"{lane.max_inflight} {lane.name} calls are already outstanding; "
                "an earlier one has not returned",
            )
            return ControlOutcome(
                ok=False,
                result={},
                status=503,
                code=CONTROL_BUSY_CODE,
                message="too many control calls are outstanding",
            )

        try:
            future: Future[Any] = lane.pool.submit(action, *args)
        except RuntimeError as exc:
            # The pool is shut down: this arrives during teardown.
            self._release(lane)
            self._degrade(
                CONTROL_FAILED_CODE,
                f"{_safe_token(label)} could not be started: {describe_exception(exc)}",
            )
            return ControlOutcome(
                ok=False,
                result={},
                status=503,
                code=CONTROL_FAILED_CODE,
                message="the server is shutting down",
            )
        future.add_done_callback(lambda _future: self._release(lane))
        return self._await_control(label, future, timeout_s, hand_off)

    def _admit(self, lane: _Lane) -> bool:
        """Take one outstanding slot on *lane*, or count the busy refusal."""
        with self._lock:
            if lane.inflight < lane.max_inflight:
                lane.inflight += 1
                return True
            self._counters.controls_refused_busy += 1
            return False

    def _await_control(
        self,
        label: str,
        future: "Future[Any]",
        timeout_s: Optional[float] = None,
        hand_off: bool = False,
    ) -> ControlOutcome:
        """Wait the deadline, then answer with or without the callable.

        ``wait()`` rather than ``future.result(timeout=…)`` deliberately: in
        3.11+ ``concurrent.futures.TimeoutError`` *is* ``TimeoutError``, so a
        control that itself raised ``TimeoutError`` (a socket deadline inside
        the daemon) would be reported as a control that never answered. Asking
        whether the future is done separates the two.
        """
        deadline = max(
            0.0, float(self.config.control_timeout_s if timeout_s is None else timeout_s)
        )
        done, _pending = wait([future], timeout=deadline)
        if not done and hand_off:
            with self._lock:
                self._counters.chats_handed_off += 1
            return ControlOutcome(
                ok=False, result={}, status=202, code="", message="still running; kept by its id"
            )
        if not done:
            with self._lock:
                self._counters.controls_timed_out += 1
            self._degrade(
                CONTROL_TIMEOUT_CODE,
                f"{_safe_token(label)} did not return within {deadline}s and was abandoned",
            )
            return ControlOutcome(
                ok=False,
                result={},
                status=503,
                code=CONTROL_TIMEOUT_CODE,
                message="the control did not answer in time",
            )
        try:
            result = future.result()
        except Exception as exc:  # noqa: BLE001  # a control's fault is not the server's death
            self._degrade(
                CONTROL_FAILED_CODE, f"{_safe_token(label)} raised: {describe_exception(exc)}"
            )
            return ControlOutcome(
                ok=False,
                result={},
                status=500,
                code=CONTROL_FAILED_CODE,
                message="the control failed; see the daemon's log",
            )
        return ControlOutcome(
            ok=True,
            result=result if isinstance(result, dict) else {},
            status=200,
            code="",
            message="",
        )

    def _release(self, lane: _Lane) -> None:
        """One outstanding call on *lane* finished — on time or long after."""
        with self._lock:
            lane.inflight = max(0, lane.inflight - 1)
