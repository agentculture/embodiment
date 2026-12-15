"""An arrival in the audio: a tone when it comes, then Gwen's words at a gap (D5 t19).

Spec claim c44, honesty condition h32 and obligation o10 (culture-agents
``docs/specs/2026-12-12-d5-embodiment-integration.md``). An arrival (the end, question or
failure of a run Gwen started, or an event a workflow relayed) is heard without talking
over the operator:

- **The tone.** When an arrival of a level that speaks comes, a short tone is played as
  raw samples through the playback path (the path the daemon's warm-up silence takes), if
  live voice is on, nobody holds the floor and Gwen is not speaking. Otherwise it is
  skipped and counted, never deferred: a tone is "something arrived", and a late one says
  nothing true. Arrivals that come together share one tone.
- **The words.** Gwen's own words about it, the reply of the turn the daemon started for
  it (:mod:`embodiment.daemon.arrival_turns`), wait for a gap, nobody holding the floor and
  Gwen not speaking (so after her reply), inside the arrival's window
  (:data:`ARRIVAL_SPEECH_WINDOW_S` from when Gwen received it). They are spoken through
  the Unprompted seam (:class:`embodiment.daemon.recall_events.Unprompted`: dedup,
  window, floor, busy, speakable), one sentence at a time, and dropped after the window;
  the arrival stays in the chat and in her next turn either way.
- **Barge-in** stops the words like any speech: the daemon's own barge-in path stops the
  voice, and the seam checks the floor before every sentence, so nothing more is said.
  Neither the ears thread nor the barge-in path is changed for this.

**The level cap** (:data:`ENV_SPEECH_LEVEL`) is Gwen's configuration: ``off`` (the
default: nothing is heard, no tone and no words), ``normal`` lets normal and urgent
arrivals be heard, ``urgent`` only urgent ones. Quiet is "chat only" and is never heard.
A value that is none of these is read as ``off`` (the narrowest choice: a mistyped setting
never makes her speak) and status says the setting was not valid.

Pure orchestration over an injected :class:`AudioHost`; the counters are in memory.
"""

from __future__ import annotations

import math
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from embodiment.arrivals.store import NORMAL, URGENT
from embodiment.audio.endpoint import SAMPLE_RATE_HZ
from embodiment.daemon.recall_events import (
    DROP_BUSY,
    DROP_CLOSED,
    DROP_FLOOR_HELD,
    DROP_OUTSIDE_WINDOW,
    DROP_SPEAK_FAILED,
    DROP_SUPERSEDED,
    Unprompted,
    UnpromptedEvent,
)
from embodiment.voice import BARGE_IN_BOUND_S  # noqa: F401  # the bound o10 names

#: The setting: ``off`` (unset: nothing is heard), ``normal`` (normal and urgent are
#: heard) or ``urgent``.
ENV_SPEECH_LEVEL = "EMBODIMENT_SPEECH_LEVEL"
OFF = "off"
DEFAULT_SPEECH_LEVEL = OFF
_CAPS = {
    OFF: frozenset(),
    NORMAL: frozenset({NORMAL, URGENT}),
    URGENT: frozenset({URGENT}),
}

#: How long after Gwen received an arrival her words about it may still start. A choice,
#: not a measurement (the spec names none): long enough to wait out an exchange of a few
#: turns, short enough that words about a run do not come long after the moment. Past it
#: the words are dropped; the arrival stays in the chat and in her next turn.
ARRIVAL_SPEECH_WINDOW_S = 120.0

#: The tone: one short soft note with a fade in and out (no click). A choice.
TONE_HZ = 660.0
TONE_S = 0.15
TONE_FADE_S = 0.01
TONE_AMPLITUDE = 0.25

#: How often the worker looks for a gap while words wait (and for a tone to play).
POLL_S = 0.1
#: Words waiting at once; past it the newest are dropped and counted. A choice: the
#: daemon starts at most six turns in ten minutes (arrival_turns.MAX_ARRIVAL_TURNS).
MAX_WAITING_WORDS = 8

#: The source label the Unprompted seam counts these utterances under.
SOURCE = "arrival"
#: Degradation codes.
ARRIVAL_TONE_FAILED = "app-arrival-tone-failed"
ARRIVAL_AUDIO_FAULT = "app-arrival-audio-fault"

#: Outcomes, counted under ``status()["arrival_audio"]["tones"|"words"]``.
PLAYED, MERGED, SPOKEN, INTERRUPTED = "played", "merged", "spoken", "interrupted"
WAITING, QUEUED, CAPPED, FAILED = "waiting", "queued", "capped", "failed"
SKIPPED_LEVEL, SKIPPED_VOICE_OFF = "level", "voice-off"
SKIPPED_FLOOR_HELD, SKIPPED_BUSY = DROP_FLOOR_HELD, DROP_BUSY
OUTSIDE_WINDOW, CLOSED = DROP_OUTSIDE_WINDOW, DROP_CLOSED
#: Words dropped at the gap because every arrival they were for had been seen meanwhile.
ALREADY_SEEN = "seen"
_RETRY = frozenset({DROP_FLOOR_HELD, DROP_BUSY})
#: The arrival field this module reads for the cap.
_LEVEL = "level"


@dataclass(frozen=True)
class SpeechCap:
    """The level cap in effect: its name, the levels it lets be heard, and whether the
    setting it was read from was valid."""

    name: str
    levels: frozenset
    valid: bool


def speech_level_cap(value: Optional[str]) -> SpeechCap:
    """:data:`ENV_SPEECH_LEVEL` read as the cap; an unknown value speaks less."""
    raw = str(value or "").strip().lower()
    if not raw:
        return SpeechCap(DEFAULT_SPEECH_LEVEL, _CAPS[DEFAULT_SPEECH_LEVEL], True)
    if raw in _CAPS:
        return SpeechCap(raw, _CAPS[raw], True)
    return SpeechCap(OFF, _CAPS[OFF], False)


def tone_pcm(rate: int = SAMPLE_RATE_HZ) -> bytes:
    """The tone as 16-bit little-endian mono samples at *rate* (the playback rate)."""
    count = int(rate * TONE_S)
    fade = max(1, int(rate * TONE_FADE_S))
    peak = TONE_AMPLITUDE * 32767
    samples = []
    for index in range(count):
        envelope = min(1.0, index / fade, (count - 1 - index) / fade)
        samples.append(int(peak * envelope * math.sin(2 * math.pi * TONE_HZ * index / rate)))
    return struct.pack(f"<{count}h", *samples)


@dataclass(frozen=True)
class AudioHost:
    """What the daemon lends the arrival audio.

    *play*: raw samples to the playback path, ``False`` when it failed (already recorded).
    *speak*: one sentence to the voice. *live*: live voice is on (an ear and a voice).
    *floor_held*: someone holds the floor, or a turn is in flight. *busy*: Gwen is
    speaking. *record*: a degradation (code, reason). *unseen*: whether the arrival under
    an id is still not seen by the operator (none: every arrival counts as unseen).
    """

    play: Callable[[bytes], bool]
    speak: Callable[[str], object]
    live: Callable[[], bool]
    floor_held: Callable[[], bool]
    busy: Callable[[], bool]
    record: Callable[[str, str], None]
    unseen: Optional[Callable[[str], bool]] = None


class QuietReplies:
    """The voice's bus as the arrival words see it (review finding 5).

    The daemon publishes an arrival reply once, whole and marked ``started_by``, when it
    keeps it. ``Voice.speak`` publishes each sentence it is given as a ``reply`` of its own,
    so speaking those words would show the reply a second time, unmarked. While
    :meth:`quiet` is held on a thread, a ``reply`` that thread publishes is not passed on
    (counted in :attr:`withheld`); every other publish, and any publish on another thread,
    goes to the bus unchanged. ``Voice`` and its barge-in are not changed.
    """

    def __init__(self, bus: Any) -> None:
        self.bus = bus
        self._local = threading.local()
        self.withheld = 0

    def publish(self, kind: str, data: Optional[dict[str, Any]] = None) -> Any:
        if kind == "reply" and getattr(self._local, "quiet", False):
            self.withheld += 1
            return None
        return self.bus.publish(kind, data)

    def quiet(self) -> "_Quiet":
        return _Quiet(self._local)


class _Quiet:
    def __init__(self, local: threading.local) -> None:
        self._local = local

    def __enter__(self) -> None:
        self._local.quiet = True

    def __exit__(self, *_exc: object) -> None:
        self._local.quiet = False


@dataclass(frozen=True)
class _Words:
    key: str
    text: str
    not_after: float
    still_relevant: Optional[Callable[[], bool]] = None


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


def _received(arrival: dict[str, Any], wall: Callable[[], float]) -> float:
    value = arrival.get("received_at")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return wall()
