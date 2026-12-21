"""embodiment.daemon.recall_events_late — the late-arrival path of ``BackgroundRecall``.

Moved out of ``embodiment.daemon.recall_events`` unchanged; ``recall_events`` re-exports every name.

The follow-up, and why its window is a parameter
-------------------------------------------------
A recall that lands after the reply becomes **at most one** follow-up for that
turn (``c60``), spoken only if its relevance clears
:attr:`RecallEventsConfig.follow_up_threshold` (the calibrated ``c52``
threshold), only while nobody holds the floor, and only if it landed within
:attr:`RecallEventsConfig.follow_up_window_s` of the reply's end.

Both default to ``None``, which turns follow-ups **off** — every late arrival
is then dropped and counted as ``no-window`` / ``no-threshold``. That is
deliberate, and it is lesson 1 of ``CLAUDE.md``: *a clock sized against the
wrong quantity silently becomes the measurement.* The window bounds how late
after a reply a memory may still be spoken; the quantity it must be derived
from is the measured recall-arrival distribution this module publishes, and
that has not been measured yet (plan task ``t18``). A number written here
today would be a guess wearing a constant's name. The window gates the
**arrival** — measured from reply end to arrival — not the moment speech
starts, so the follow-up completion's own latency comes on top of it; whoever
sizes the window from ``t18``'s numbers must size it with that in mind.

A recall with no relevance score (keyword mode reports none) never clears a
threshold, so in keyword mode a late memory is dropped rather than spoken on
an unscored guess.
"""

from __future__ import annotations

from typing import Optional

from embodiment import safe_reason
from embodiment.daemon.recall_events_types import (
    DROP_BELOW_THRESHOLD,
    DROP_CHOSE_SILENCE,
    DROP_CLOSED,
    DROP_NO_THRESHOLD,
    DROP_NO_WINDOW,
    DROP_OUTSIDE_WINDOW,
    DROP_RECALL_FAILED,
    LANDED_BEFORE_FIRST_SENTENCE,
    LANDED_DROPPED,
    LANDED_DURING_REPLY,
    LANDED_FOLLOW_UP,
    PURPOSE_FOLLOW_UP,
    RECALL_EVENTS_RECALL_FAILED,
    RECALL_EVENTS_SEAM_FAILED,
    CompletionRequest,
    Recalled,
    UnpromptedEvent,
    _Arrival,
    _coerce_recalled,
    _finite,
    _start_thread,
    _Turn,
)


class _RecallLate:
    """Methods of ``BackgroundRecall``, moved here unchanged."""

    def _start_recall(self, turn: _Turn) -> None:
        with self._lock:
            self._pending += 1

        def job() -> None:
            self._recall_job(turn)

        try:
            if self._spawn is None:
                thread = _start_thread(job)
                with self._lock:
                    self._threads = [t for t in self._threads if t.is_alive()] + [thread]
            else:
                self._spawn(job)
        except Exception as exc:  # noqa: BLE001  # no thread, no recall: the turn replies
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            arrival = _Arrival(recalled=Recalled(), failed=True, at=None)
            with self._lock:
                turn.classified = True
                self._count_locked(turn, arrival, LANDED_DROPPED, DROP_RECALL_FAILED)

    def _recall_job(self, turn: _Turn) -> None:
        """The spawned job. Never raises: the thread has nobody to raise to."""
        try:
            try:
                recalled, failed = _coerce_recalled(self._recall(turn.query)), False
            except Exception as exc:  # noqa: BLE001  # memory is a seam
                self._record(RECALL_EVENTS_RECALL_FAILED, safe_reason.describe_exception(exc))
                recalled, failed = Recalled(), True
            arrival = _Arrival(recalled=recalled, failed=failed, at=self._now())
            with self._lock:
                if turn.replying and not self._closed:
                    turn.pending = arrival
                    return
            self._late(turn, arrival)
        except Exception as exc:  # noqa: BLE001  # last resort for the thread
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
        finally:
            turn.landed.set()  # ends a head-start wait: landed, failed or handed on

    def _take(self, turn: _Turn) -> tuple[Optional[_Arrival], str]:
        """At a sentence boundary: claim a pending arrival and classify it, once."""
        with self._lock:
            arrival = turn.pending
            if arrival is None or turn.classified:
                return None, ""
            turn.pending = None
            turn.classified = True
            reason = self._unusable(arrival)
            if reason:
                self._count_locked(turn, arrival, LANDED_DROPPED, reason)
                return None, ""
            landed = LANDED_DURING_REPLY if turn.spoken else LANDED_BEFORE_FIRST_SENTENCE
            self._count_locked(turn, arrival, landed, "")
            return arrival, landed

    def _finish(self, turn: _Turn) -> Optional[_Arrival]:
        """The reply is over. Hand back an arrival that landed but was never taken."""
        done_at = self._now()
        with self._lock:
            turn.replying = False
            turn.reply_done_at = done_at
            self._replying = max(0, self._replying - 1)
            arrival, turn.pending = turn.pending, None
            return arrival if not turn.classified else None

    def _late(self, turn: _Turn, arrival: _Arrival) -> None:
        """An arrival after the reply: at most one follow-up, otherwise dropped."""
        with self._lock:
            if turn.classified:
                return
            turn.classified = True
            reason = DROP_CLOSED if self._closed else self._unusable(arrival)
        reason = reason or self._late_gate(turn, arrival)
        if reason:
            with self._lock:
                self._count_locked(turn, arrival, LANDED_DROPPED, reason)
            return

        window = float(self._config.follow_up_window_s or 0.0)
        memory = arrival.recalled.rendered
        spoken = tuple(turn.spoken)
        event = UnpromptedEvent(
            source="recall",
            key=f"recall-turn-{turn.turn_id}",
            compose=lambda: self._compose_follow_up(turn.query, memory, spoken),
            not_after=(turn.reply_done_at or 0.0) + window,
            still_relevant=lambda: self._is_latest(turn.turn_id),
        )
        outcome = self._unprompted.offer(event)
        with self._lock:
            if outcome.spoken:
                self._count_locked(turn, arrival, LANDED_FOLLOW_UP, "")
            else:
                self._count_locked(turn, arrival, LANDED_DROPPED, outcome.reason or "unknown")

    def _late_gate(self, turn: _Turn, arrival: _Arrival) -> str:
        if turn.silent:
            return DROP_CHOSE_SILENCE
        threshold = _finite(self._config.follow_up_threshold)
        if threshold is None:
            return DROP_NO_THRESHOLD
        relevance = arrival.recalled.relevance
        if relevance is None or relevance < threshold:
            return DROP_BELOW_THRESHOLD
        window = _finite(self._config.follow_up_window_s)
        if window is None:
            return DROP_NO_WINDOW
        if arrival.at is None or turn.reply_done_at is None:
            return DROP_OUTSIDE_WINDOW
        if arrival.at - turn.reply_done_at > window:
            return DROP_OUTSIDE_WINDOW
        return ""

    def _compose_follow_up(self, query: str, memory: str, spoken: tuple[str, ...]) -> str:
        """The follow-up's words. A raise or unusable text is dropped by :class:`Unprompted`
        (recorded there), never replaced by a fallback."""
        return self._complete(CompletionRequest(PURPOSE_FOLLOW_UP, query, memory, spoken))
