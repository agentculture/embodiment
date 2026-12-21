"""embodiment.daemon.arrival_voice.service — the arrival voice service.

Moved out of ``embodiment.daemon.arrival_voice`` unchanged; ``arrival_voice`` re-exports every name.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Iterable, Optional

from embodiment.daemon.arrival_voice.types import (
    _LEVEL,
    _RETRY,
    ALREADY_SEEN,
    ARRIVAL_AUDIO_FAULT,
    ARRIVAL_SPEECH_WINDOW_S,
    CAPPED,
    CLOSED,
    ENV_SPEECH_LEVEL,
    FAILED,
    INTERRUPTED,
    MAX_WAITING_WORDS,
    MERGED,
    OUTSIDE_WINDOW,
    PLAYED,
    POLL_S,
    QUEUED,
    SKIPPED_BUSY,
    SKIPPED_FLOOR_HELD,
    SKIPPED_LEVEL,
    SKIPPED_VOICE_OFF,
    SOURCE,
    SPOKEN,
    WAITING,
    AudioHost,
    _received,
    _Words,
    speech_level_cap,
    tone_pcm,
)
from embodiment.daemon.recall_events import (
    DROP_SPEAK_FAILED,
    DROP_SUPERSEDED,
    Unprompted,
    UnpromptedEvent,
)


class ArrivalVoice:
    """The tone and the words for arrivals. Only the worker plays or speaks."""

    def __init__(
        self,
        host: AudioHost,
        *,
        level: Optional[str] = None,
        window_s: float = ARRIVAL_SPEECH_WINDOW_S,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._host = host
        self._cap = speech_level_cap(level)
        self._window_s = float(window_s)
        self._wall = wall
        self._tone = tone_pcm()
        self._unprompted = Unprompted(
            speak=lambda sentence: self._host.speak(sentence),
            floor_held=lambda: self._host.floor_held(),
            clock=wall,
            busy=lambda: self._host.busy(),
            record=lambda code, reason: self._host.record(code, reason),
        )
        self._lock = threading.Lock()
        self._tones_waiting = 0
        self._waiting: deque[_Words] = deque()
        self._tones: dict[str, int] = {}
        self._words: dict[str, int] = {}
        self._faults = 0
        self._fault_names: set[str] = set()
        self._kick = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def speaks(self, level: Any) -> bool:
        """Whether an arrival of *level* is heard under the cap."""
        return level in self._cap.levels

    # -- what the daemon calls ----------------------------------------------------------

    def arrived(self, data: Any) -> bool:
        """A new arrival was published (the bus ``arrival`` event): ask for a tone.
        ``True`` when one was asked for; a seen mark or a level the cap holds back asks
        for none."""
        if not isinstance(data, dict) or data.get("seen") is not False:
            return False
        if not self.speaks(data.get(_LEVEL)):
            self._count(self._tones, SKIPPED_LEVEL)
            return False
        with self._lock:
            self._tones_waiting += 1
        self._kick.set()
        return True

    def say(self, arrivals: Iterable[dict[str, Any]], text: str) -> str:
        """Gwen's words about *arrivals* (her reply to them): queued to wait for a gap.
        :data:`WAITING`, or why they will not be heard."""
        heard = [a for a in arrivals if isinstance(a, dict) and self.speaks(a.get(_LEVEL))]
        if not heard:
            return self._count(self._words, SKIPPED_LEVEL)
        if not self._host.live():
            return self._count(self._words, SKIPPED_VOICE_OFF)
        received = max(_received(a, self._wall) for a in heard)
        key = "arrival:" + ",".join(sorted(str(a.get("arrival_id")) for a in heard))
        words = _Words(
            key=key,
            text=text,
            not_after=received + self._window_s,
            still_relevant=self._any_unseen([str(a.get("arrival_id")) for a in heard]),
        )
        with self._lock:
            if len(self._waiting) >= MAX_WAITING_WORDS:
                self._words[CAPPED] = self._words.get(CAPPED, 0) + 1
                return CAPPED
            self._waiting.append(words)
            self._words[QUEUED] = self._words.get(QUEUED, 0) + 1
        self._kick.set()
        return WAITING

    def _any_unseen(self, ids: list[str]) -> Optional[Callable[[], bool]]:
        """The check asked at the gap: some arrival the words are for is still unseen."""
        unseen = self._host.unseen
        if unseen is None:
            return None
        return lambda: any(unseen(arrival_id) for arrival_id in ids)

    # -- one look -----------------------------------------------------------------------

    def pump(self) -> None:
        """Play the tone asked for, then try the oldest words waiting."""
        self._pump_tone()
        self._pump_words()

    def _pump_tone(self) -> None:
        with self._lock:
            asked, self._tones_waiting = self._tones_waiting, 0
        if not asked:
            return
        outcome = self._gate()
        if not outcome:
            outcome = PLAYED if self._host.play(self._tone) else FAILED
        with self._lock:
            if outcome == PLAYED:
                self._tones[PLAYED] = self._tones.get(PLAYED, 0) + 1
                self._tones[MERGED] = self._tones.get(MERGED, 0) + asked - 1
            else:
                self._tones[outcome] = self._tones.get(outcome, 0) + asked

    def _gate(self) -> str:
        """Why nothing may play now, or ``""``."""
        if not self._host.live():
            return SKIPPED_VOICE_OFF
        if self._unprompted.floor_held():
            return SKIPPED_FLOOR_HELD
        if self._host.busy():
            return SKIPPED_BUSY
        return ""

    def _pump_words(self) -> None:
        with self._lock:
            words = self._waiting[0] if self._waiting else None
        if words is None:
            return
        outcome = self._try_words(words)
        if outcome != WAITING:
            self._done(words, outcome)

    def _try_words(self, words: _Words) -> str:
        """What became of *words* on this look: :data:`WAITING` while there is no gap."""
        if self._wall() > words.not_after:
            return OUTSIDE_WINDOW
        gate = self._gate()
        if gate == SKIPPED_VOICE_OFF:
            return gate
        if gate:
            return WAITING
        outcome = self._unprompted.offer(
            UnpromptedEvent(
                source=SOURCE,
                key=words.key,
                text=words.text,
                not_after=words.not_after,
                still_relevant=words.still_relevant,
            )
        )
        if not outcome.spoken and outcome.reason in _RETRY:
            return WAITING  # the gap closed between the look and the words: wait again
        return self._words_outcome(outcome)

    def _words_outcome(self, outcome: Any) -> str:
        if outcome.spoken:
            return INTERRUPTED if outcome.reason else SPOKEN
        if outcome.reason == DROP_SPEAK_FAILED and self._unprompted.floor_held():
            return INTERRUPTED  # the floor was taken before the first sentence
        if outcome.reason == DROP_SUPERSEDED:
            return ALREADY_SEEN  # the only relevance check these words carry
        return outcome.reason

    def _done(self, words: _Words, outcome: str) -> None:
        with self._lock:
            if self._waiting and self._waiting[0] is words:
                self._waiting.popleft()
            self._words[outcome] = self._words.get(outcome, 0) + 1

    def _count(self, counts: dict[str, int], outcome: str) -> str:
        with self._lock:
            counts[outcome] = counts.get(outcome, 0) + 1
        return outcome

    # -- the worker ---------------------------------------------------------------------

    def safe_pump(self) -> bool:
        """One look that never ends the worker: a fault is counted, recorded once per
        distinct fault per outage, and ``False`` is returned."""
        try:
            self.pump()
        except Exception as exc:  # noqa: BLE001  # a fault is counted; never a dead thread
            name = type(exc).__name__
            with self._lock:
                self._faults += 1
                new = name not in self._fault_names
                self._fault_names.add(name)
            if new:
                self._host.record(ARRIVAL_AUDIO_FAULT, name)
            return False
        with self._lock:
            self._fault_names.clear()
        return True

    def start(self, stop: threading.Event, poll_s: float = POLL_S) -> threading.Thread:
        """The worker: one look per kick or per *poll_s*, until *stop*."""

        def loop() -> None:
            while not stop.is_set():
                self._kick.wait(poll_s)
                self._kick.clear()
                if stop.is_set():
                    break
                self.safe_pump()

        thread = threading.Thread(target=loop, name="embodiment-arrival-voice", daemon=True)
        self._thread = thread
        thread.start()
        return thread

    def stop(self, stop: threading.Event, deadline: float) -> bool:
        """Set *stop*, wake the worker, wait for it within *deadline*; words still
        waiting are dropped and counted."""
        stop.set()
        self._kick.set()
        thread = self._thread
        stopped = True
        if thread is not None:
            thread.join(max(0.0, float(deadline)))
            stopped = not thread.is_alive()
        with self._lock:
            dropped = len(self._waiting)
            self._waiting.clear()
            if dropped:
                self._words[CLOSED] = self._words.get(CLOSED, 0) + dropped
        return stopped

    # -- status -------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """``status()["arrival_audio"]``: the cap, the window, and counters that move."""
        with self._lock:
            return {
                "setting": ENV_SPEECH_LEVEL,
                "enabled": bool(self._cap.levels),
                "state": (
                    f"on: {self._cap.name}"
                    if self._cap.levels
                    else f"off: set {ENV_SPEECH_LEVEL} to normal or urgent to turn it on"
                ),
                "level_cap": self._cap.name,
                "cap_valid": self._cap.valid,
                "speaks": sorted(self._cap.levels),
                "window_s": self._window_s,
                "tones": dict(self._tones),
                "words": dict(self._words),
                "waiting": len(self._waiting),
                "faults": self._faults,
                "unprompted": self._unprompted.status(),
            }
