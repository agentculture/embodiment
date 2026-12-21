"""The run-claim check's word queue, thread and status (moved from
:mod:`embodiment.runs.claims`)."""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Optional

from embodiment.daemon.recall_events import UnpromptedEvent
from embodiment.runs.claims_common import (
    _RETRY,
    CAPPED,
    CLOSED,
    ENV_RUN_CLAIM_CHECK,
    INTERRUPTED,
    OUTSIDE_WINDOW,
    POLL_S,
    RUN_CLAIM_FAULT,
    SOURCE,
    SPOKEN,
    VOICE_OFF,
    Reply,
    _Words,
)


class _ClaimLoop:
    """The queued correction words, the worker thread, and ``status()``."""

    def _queue_words(self, reply: Reply, text: str) -> None:
        if not self._host.live():
            self._count_words(VOICE_OFF)
            return
        key = f"{SOURCE}:{reply.conversation}:{reply.turn_id}"
        words = _Words(key, text, self._wall() + self._window_s)
        with self._lock:
            if len(self._words) >= self._max_waiting:
                self._spoken[CAPPED] = self._spoken.get(CAPPED, 0) + 1
                return
            self._words.append(words)

    def _pump_words(self) -> None:
        with self._lock:
            words = self._words[0] if self._words else None
        if words is None:
            return
        outcome = self._try_words(words)
        if outcome is None:
            return
        with self._lock:
            if self._words and self._words[0] is words:
                self._words.popleft()
        self._count_words(outcome)

    def _try_words(self, words: _Words) -> Optional[str]:
        """What became of *words*; ``None`` while they wait for a gap."""
        if self._wall() > words.not_after:
            return OUTSIDE_WINDOW
        if not self._host.live():
            return VOICE_OFF
        outcome = self._unprompted.offer(
            UnpromptedEvent(
                source=SOURCE, key=words.key, text=words.text, not_after=words.not_after
            )
        )
        if outcome.spoken:
            return INTERRUPTED if outcome.reason else SPOKEN
        return None if outcome.reason in _RETRY else outcome.reason

    def _count_words(self, outcome: str, count: int = 1) -> None:
        with self._lock:
            self._spoken[outcome] = self._spoken.get(outcome, 0) + count

    def _record(self, code: str, reason: str) -> None:
        self._host.record(code, reason)  # the daemon's record never raises

    def safe_pump(self) -> bool:
        """One look that never ends the worker: a fault is counted and recorded."""
        try:
            self.pump()
        except Exception as exc:  # noqa: BLE001  # a fault is counted; never a dead thread
            with self._lock:
                self._counts["faults"] += 1
            self._record(RUN_CLAIM_FAULT, type(exc).__name__)
            return False
        return True

    def start(self, stop: threading.Event, poll_s: float = POLL_S) -> threading.Thread:
        """The worker thread, until *stop* (:meth:`_run`)."""
        self._thread = threading.Thread(
            target=self._run, args=(stop, poll_s), name="embodiment-run-claims", daemon=True
        )
        self._thread.start()
        return self._thread

    def _run(self, stop: threading.Event, poll_s: float) -> None:
        """One look per kick or per *poll_s*; a backlog is looked at without waiting."""
        while not stop.is_set():
            if not self.waiting():
                self._kick.wait(poll_s)
            self._kick.clear()
            if not stop.is_set():
                self.safe_pump()

    def stop(self, stop: threading.Event, deadline: float) -> bool:
        """Set *stop*, wake the worker, wait for it within *deadline*; replies and words
        still waiting are dropped and counted (``closed``)."""
        stop.set()
        self._kick.set()
        if self._thread is not None:
            self._thread.join(max(0.0, float(deadline)))
        with self._lock:
            self._counts["closed"] += len(self._queue)
            self._queue.clear()
            left, self._words = len(self._words), deque()
        if left:
            self._count_words(CLOSED, left)
        return self._thread is None or not self._thread.is_alive()

    def _state(self) -> str:
        if not self._enabled:
            return f"off: set {ENV_RUN_CLAIM_CHECK}=on to turn it on"
        if not self._lane_on:
            return "off: the runs lane is off (the check reads replies only while it is on)"
        return "on"

    def status(self) -> dict[str, Any]:
        """``status()["run_claims"]``: the switch, the threshold and counters; no text."""
        thread = self._thread
        with self._lock:
            return {
                "enabled": self._enabled,
                "switch": ENV_RUN_CLAIM_CHECK,
                "switch_valid": self._switch_valid,
                "default": "off",
                "turn_on_with": f"{ENV_RUN_CLAIM_CHECK}=on",
                "state": self._state(),
                "decider": "configured" if self._decider is not None else "not-configured",
                "threshold": self._threshold,
                **self._counts,
                "undecided_codes": dict(self._undecided),
                "last_latency_s": self._last_latency,
                "last_code": self._last_code or None,
                "waiting": len(self._queue),
                "worker": "running" if thread is not None and thread.is_alive() else "stopped",
                "spoken": dict(self._spoken),
                "speech_window_s": self._window_s,
            }
