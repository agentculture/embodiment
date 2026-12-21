"""embodiment.daemon.arrival_turns.tick — one tick of arrival turns.

Moved out of ``embodiment.daemon.arrival_turns`` unchanged; ``arrival_turns`` re-exports every name.
"""

from __future__ import annotations

from typing import Any, Sequence

from embodiment import safe_reason
from embodiment.daemon.arrival_fence import ARRIVAL_ID, fence_arrivals
from embodiment.daemon.arrival_turns.types import (
    _GIVEN_UP,
    _SKIPPED_OFF,
    _STARTED,
    AGENT_HELD,
    ARRIVAL_TURN_FAILED,
    ARRIVAL_TURN_NO_SESSION,
    ARRIVAL_TURN_RETRY_S,
    CAPPED,
    EMPTY,
    FAILED,
    MAX_ARRIVAL_TURN_ATTEMPTS,
    NOTHING,
    SILENT,
    SKIPPED_OFF,
    SUPERSEDED,
    WAITING,
    ArrivalHost,
    ArrivalTurn,
    one_conversation,
    outcome_of,
)


class _ArrivalTick:
    """Methods of ``ArrivalTurns``, moved here unchanged."""

    def tick(self, host: ArrivalHost) -> str:
        """Start at most ONE turn for the arrivals waiting; what happened."""
        batch = one_conversation(self._startable())
        if not batch:
            return NOTHING
        if not self._enabled:
            self._note_once(_SKIPPED_OFF, batch)
            return SKIPPED_OFF
        if host.busy():
            return WAITING  # the operator's turn holds the conversation: it waits
        now = self._clock()
        with self._lock:
            allowed = self._cap.allows(now)
            backing_off = self._retry_at is not None and now < self._retry_at
        if not allowed:
            self._note_once(CAPPED, batch)
            return CAPPED
        if backing_off:
            return FAILED
        session, conversation = host.session_for(batch[0])
        if session is None and conversation == AGENT_HELD:
            return self._give_up(batch)
        if session is None:
            return self._no_session(host, now)
        with self._lock:
            self._retry_at = None
            self._cap.note(now)
            self._counts[_STARTED] += 1
            generation = self._generation
        turn = ArrivalTurn(
            arrivals=tuple(batch),
            conversation=conversation,
            block=fence_arrivals(batch, conversation),
            generation=generation,
        )
        return self._finish(host, turn, session, self._complete(host, turn, session))

    def _give_up(self, batch: Sequence[dict[str, Any]]) -> str:
        """No turn will ever start for these arrivals (the host recorded why): they leave the
        ones that may start a turn, counted once each. They stay on the page."""
        with self._lock:
            for arrival in batch:
                arrival_id = arrival[ARRIVAL_ID]
                if self._attempts.get(arrival_id, 0) < MAX_ARRIVAL_TURN_ATTEMPTS:
                    self._attempts[arrival_id] = MAX_ARRIVAL_TURN_ATTEMPTS
                    self._counts[_GIVEN_UP] += 1
        return FAILED

    def _no_session(self, host: ArrivalHost, now: float) -> str:
        """No conversation to continue: recorded once per outage, asked again later."""
        with self._lock:
            first = self._retry_at is None
            self._retry_at = now + ARRIVAL_TURN_RETRY_S
            if first:
                self._counts[FAILED] += 1
        if first:
            host.record(ARRIVAL_TURN_NO_SESSION, "no conversation to continue for an arrival")
        return FAILED

    def _complete(self, host: ArrivalHost, turn: ArrivalTurn, session: Any) -> tuple[str, str]:
        try:
            result, fallback = host.complete(turn, session)
        except Exception as exc:  # noqa: BLE001  # a started turn never kills its worker
            host.record(ARRIVAL_TURN_FAILED, safe_reason.describe_exception(exc))
            return EMPTY, ""
        return outcome_of(result, fallback)

    def _finish(
        self, host: ArrivalHost, turn: ArrivalTurn, session: Any, outcome: tuple[str, str]
    ) -> str:
        """Keep the outcome only when the turn still stands: nothing took the
        conversation meanwhile and the daemon is not stopping."""
        kind, text = outcome
        if self.superseded(turn):
            self._count(SUPERSEDED)
            return SUPERSEDED  # the operator spoke: the late result is dropped
        if kind == EMPTY:
            self._tried(turn)
            self._count(EMPTY)
            return EMPTY
        if kind == SILENT and host.busy():
            self._count(SUPERSEDED)
            return SUPERSEDED  # a turn began, or the daemon stops: no event, nothing read
        if kind == SILENT:
            host.silent(turn, text)
        elif not host.write(turn, session, text):
            self._count(SUPERSEDED)
            return SUPERSEDED
        if self._store is not None:
            self._store.mark_entered(turn.ids)
        self._count(kind)
        return kind

    def _tried(self, turn: ArrivalTurn) -> None:
        with self._lock:
            for arrival_id in turn.ids:
                tries = self._attempts.get(arrival_id, 0) + 1
                self._attempts[arrival_id] = tries
                if tries == MAX_ARRIVAL_TURN_ATTEMPTS:
                    self._counts[_GIVEN_UP] += 1
