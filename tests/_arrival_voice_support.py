"""Shared helpers for the ``test_arrival_voice`` parts."""

from __future__ import annotations

from typing import Any, Optional

from embodiment.arrivals.store import NORMAL
from embodiment.daemon import arrival_voice as av

RECEIVED = 1_000.0

WORDS = "A run you started has finished. The tests pass now."

FIRST = "A run you started has finished."

K_TONES = "tones"

K_WORDS = "words"

K_WAITING = "waiting"


class Room:
    """The daemon as the arrival audio sees it: a playback path, a voice, the floor."""

    def __init__(self) -> None:
        self.now = RECEIVED
        self.live_on = True
        self.held = False
        self.busy_now = False
        self.play_ok = True
        self.played: list[bytes] = []
        self.said: list[str] = []
        self.records: list[tuple[str, str]] = []
        self.on_speak: Optional[Any] = None

    def play(self, pcm: bytes) -> bool:
        self.played.append(pcm)
        return self.play_ok

    def speak(self, sentence: str) -> None:
        self.said.append(sentence)
        if self.on_speak is not None:
            self.on_speak(sentence)

    def host(self) -> av.AudioHost:
        return av.AudioHost(
            play=self.play,
            speak=self.speak,
            live=lambda: self.live_on,
            floor_held=lambda: self.held,
            busy=lambda: self.busy_now,
            record=lambda code, reason: self.records.append((code, reason)),
        )


def _voice(room: Room, level: str = NORMAL, **kw: Any) -> av.ArrivalVoice:
    return av.ArrivalVoice(room.host(), level=level, wall=lambda: room.now, **kw)


def _arrival(arrival_id: str = "a1", level: str = NORMAL, received: float = RECEIVED) -> dict:
    return {"arrival_id": arrival_id, "level": level, "received_at": received}


def _event(arrival_id: str = "a1", level: str = NORMAL, seen: bool = False) -> dict:
    return {"id": arrival_id, "level": level, "seen": seen, "at": RECEIVED}
