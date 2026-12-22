"""embodiment.daemon.recall_events.background — recall that runs beside a voice turn.

Moved out of ``embodiment.daemon.recall_events`` unchanged; ``recall_events`` re-exports every name.

Where an arrival lands, and the four counters
---------------------------------------------
Every recall that comes back (or fails) increments **exactly one** of
(``c62``/``h50``):

* :data:`LANDED_BEFORE_FIRST_SENTENCE` — taken up before anything was spoken;
  the whole reply comes from a completion that saw the memory.
* :data:`LANDED_DURING_REPLY` — taken up after sentence *k*; sentences
  *k+1..n* come from the remainder completion (or a restart, below).
* :data:`LANDED_FOLLOW_UP` — landed after the reply and was spoken as the one
  memory follow-up for that turn.
* :data:`LANDED_DROPPED` — everything else, with the reason counted separately
  (:meth:`BackgroundRecall.status` ``dropped_reasons``): an empty or failed
  recall, a late one below the threshold, outside the window, while somebody
  holds the floor, superseded by a newer turn, or after close.

A turn that answered without memory because recall was late is **not** a
degradation (the spec says so), so a drop is counted, never recorded to the
ledger. A recall that *fails*, a seam that raises, a completion that comes
back unusable and every restart are recorded through the injected *record*
sink (C3), with reasons built from counts and class names only — never the
memory, the query or what was spoken (:mod:`embodiment.safe_reason`).

The status block also carries the arrival-time distribution (a bounded ring of
``latency_s`` from turn start and, for a late arrival, ``after_reply_end_s``),
because the follow-up window below is derived from it.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.daemon.recall_events.late import _RecallLate
from embodiment.daemon.recall_events.turn import _RecallTurn
from embodiment.daemon.recall_events.types import (
    _LANDINGS,
    DROP_EMPTY,
    DROP_RECALL_FAILED,
    LANDED_DROPPED,
    RECALL_EVENTS_SEAM_FAILED,
    CompletionRequest,
    RecallEventsConfig,
    _Arrival,
    _finite,
    _no_record,
    _Turn,
)
from embodiment.daemon.recall_events.unprompted import Unprompted
from embodiment.voice import split_sentences


def _never_said(sentence: str) -> bool:
    """The default :attr:`BackgroundRecall.already_said`: no stream voiced anything."""
    del sentence  # a reply without a stream has said nothing before its loop
    return False


class BackgroundRecall(_RecallTurn, _RecallLate):
    """One spoken turn with recall in the background. Never raises.

    Seams, all injected (``t16`` binds them to the daemon):

    * ``recall(query) -> Recalled`` — runs on the spawned job, off the turn.
    * ``complete(CompletionRequest) -> str`` — one non-streaming completion.
    * ``speak(sentence)`` — hands ONE sentence to the voice; returns when it is
      queued.
    * ``stop_playback()`` — the barge-in path; a restart reuses it.
    * ``floor_held() -> bool`` — someone is speaking (``speech_started``).
    * ``clock() -> float`` — monotonic seconds.
    * ``contradicts(memory, spoken) -> bool`` — optional; absent, no restart.
    * ``record(code, reason)`` — the degradation sink (C3).
    * ``spawn(job)`` — starts the recall job; default a daemon thread. Tests
      inject a holder so they choose the exact moment a recall lands.
    * ``unprompted`` — the shared :class:`Unprompted` seam; built over the same
      speak/floor/clock when absent.
    """

    def __init__(
        self,
        *,
        recall: Callable[[str], object],
        complete: Callable[[CompletionRequest], str],
        speak: Callable[[str], object],
        stop_playback: Callable[[], object],
        floor_held: Callable[[], bool],
        clock: Callable[[], float],
        config: Optional[RecallEventsConfig] = None,
        contradicts: Optional[Callable[[str, tuple[str, ...]], bool]] = None,
        record: Optional[Callable[[str, str], None]] = None,
        spawn: Optional[Callable[[Callable[[], None]], object]] = None,
        split: Callable[[str], list[str]] = split_sentences,
        unprompted: Optional[Unprompted] = None,
    ) -> None:
        self._recall = recall
        self._complete = complete
        self._speak = speak
        self._stop_playback = stop_playback
        self._floor_held = floor_held
        self._clock = clock
        self._config = config if isinstance(config, RecallEventsConfig) else RecallEventsConfig()
        self._contradicts = contradicts
        self._record_sink = record or _no_record
        self._spawn = spawn
        self._split = split
        #: Whether a sentence of the reply was already voiced by a stream (the daemon's
        #: spoken stream, 0.30.0): such leading sentences count as spoken before a memory is
        #: looked for, so it lands during the reply, not before it. Default: none were.
        self.already_said: Callable[[str], bool] = _never_said
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._closed = False
        self._turn_serial = 0
        self._latest_turn = 0
        self._replying = 0
        self._pending = 0
        self._landed = dict.fromkeys(_LANDINGS, 0)
        self._dropped_reasons: dict[str, int] = {}
        self._regenerations = 0
        self._restarts = 0
        self._sentences_dropped = 0
        head_start = _finite(self._config.head_start_s)
        self._head_start = head_start if head_start is not None and head_start > 0 else 0.0
        self._head_start_waits = 0
        self._head_start_hits = 0
        self._arrival_n = 0
        self._samples: deque[dict[str, Any]] = deque(maxlen=max(1, int(self._config.max_samples)))
        self._degradations: dict[str, int] = {}
        self._sink_failures = 0
        self._unprompted = unprompted or Unprompted(
            speak=lambda sentence: self._speak(sentence),
            floor_held=lambda: self._floor_held(),
            clock=lambda: self._clock(),
            busy=self._reply_in_flight,
            record=self._record,
            split=split,
        )

    # ── public surface ───────────────────────────────────────────────────

    @property
    def unprompted(self) -> Unprompted:
        """The shared unprompted-speech seam, for non-recall callers (#89, #90)."""
        return self._unprompted

    def status(self) -> dict[str, Any]:
        """Counters, the arrival distribution and the config in effect. JSON-shaped."""
        with self._lock:
            block: dict[str, Any] = {
                "arrivals": dict(self._landed),
                "dropped_reasons": dict(self._dropped_reasons),
                "pending": self._pending,
                "regenerations": self._regenerations,
                "restarts": self._restarts,
                "sentences_dropped": self._sentences_dropped,
                "arrival_n": self._arrival_n,
                "arrival_samples": [dict(sample) for sample in self._samples],
                "follow_up_window_s": self._config.follow_up_window_s,
                "follow_up_threshold": self._config.follow_up_threshold,
                "head_start_s": self._head_start,
                "head_start_waits": self._head_start_waits,
                "head_start_hits": self._head_start_hits,
                "degradations": dict(self._degradations),
                "record_sink_failures": self._sink_failures,
            }
        block["unprompted"] = self._unprompted.status()
        return block

    def close(self) -> None:
        """Stop taking turns; any later arrival is dropped as :data:`DROP_CLOSED`."""
        with self._lock:
            self._closed = True

    def wait(self, timeout: float) -> bool:
        """Join outstanding recall jobs within *timeout* seconds. True when none remain.

        Only jobs started by the default spawner can be joined; the bound is the
        caller's (``t16`` derives it from its close deadline).
        """
        budget = _finite(timeout)
        if budget is None or budget < 0:
            budget = 0.0
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            thread.join(timeout=budget / max(1, len(threads)))
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]
            return not self._threads and self._pending == 0

    # ── the reply ────────────────────────────────────────────────────────

    # ── arrivals ─────────────────────────────────────────────────────────

    @staticmethod
    def _unusable(arrival: _Arrival) -> str:
        if arrival.failed:
            return DROP_RECALL_FAILED
        if not arrival.recalled.rendered.strip():
            return DROP_EMPTY
        return ""

    def _is_latest(self, turn_id: int) -> bool:
        with self._lock:
            return self._latest_turn == turn_id

    def _reply_in_flight(self) -> bool:
        with self._lock:
            return self._replying > 0

    # ── counting and recording ───────────────────────────────────────────

    def _count_locked(self, turn: _Turn, arrival: _Arrival, landed: str, reason: str) -> None:
        """Exactly one landing per arrival. Caller holds the lock."""
        self._landed[landed] += 1
        self._pending = max(0, self._pending - 1)
        self._arrival_n += 1
        if landed == LANDED_DROPPED:
            self._dropped_reasons[reason] = self._dropped_reasons.get(reason, 0) + 1
        latency = after_end = None
        if arrival.at is not None and turn.started_at is not None:
            latency = round(arrival.at - turn.started_at, 6)
        if arrival.at is not None and turn.reply_done_at is not None:
            after_end = round(arrival.at - turn.reply_done_at, 6)
        self._samples.append(
            {"landed": landed, "latency_s": latency, "after_reply_end_s": after_end}
        )

    def _now(self) -> Optional[float]:
        try:
            return _finite(self._clock())
        except Exception as exc:  # noqa: BLE001  # no clock: no latency, no window
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return None

    def _record(self, code: str, reason: str) -> None:
        with self._lock:
            self._degradations[code] = self._degradations.get(code, 0) + 1
        try:
            self._record_sink(code, safe_reason.scrub(reason)[: safe_reason.MAX_DESCRIPTION_CHARS])
        except Exception:  # noqa: BLE001  # the sink must not break a turn; it is counted
            with self._lock:
                self._sink_failures += 1
