"""embodiment.daemon.arrival_voice.types — the constants, caps and helpers of arrival voice.

Moved out of ``embodiment.daemon.arrival_voice`` unchanged; ``arrival_voice`` re-exports every name.
"""

from __future__ import annotations

import math
import struct
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.arrivals.store import NORMAL, URGENT
from embodiment.audio.endpoint import SAMPLE_RATE_HZ
from embodiment.daemon.recall_events import (
    DROP_BUSY,
    DROP_CLOSED,
    DROP_FLOOR_HELD,
    DROP_OUTSIDE_WINDOW,
)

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


def _received(arrival: dict[str, Any], wall: Callable[[], float]) -> float:
    value = arrival.get("received_at")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return wall()
