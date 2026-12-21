"""Shared fakes, helpers and fixtures of the ``test_daemon_arrival_voice`` test parts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from embodiment.arrivals import store as st
from embodiment.daemon import arrival_turns as at
from embodiment.realtime import wire
from tests import test_daemon_arrival_turns as base

harness = base.harness


K_AUDIO = "arrival_audio"


K_TONES = "tones"


K_WORDS = "words"


LONG = "The run you started has finished. The tests pass now. The branch is ready for you."


FIRST = "The run you started has finished."


ITEM = "i1"


MARK = b"\x11\x22" * 8  # the synthesised audio of a sentence, told apart from the tone


def _audio(w: base.World) -> dict[str, Any]:
    return w.app.status()[K_AUDIO]


def _played(w: base.World) -> list[bytes]:
    return list(w.app._ear_endpoint.played)


def _voiced(w: base.World) -> list[str]:
    """What the voice spoke: the sentences it synthesised (see :func:`_world`)."""
    return list(w.synthesised)


def _world(harness: Any, tmp_path: Path, *steps: Any, **kw: Any) -> base.World:
    """A world whose voice records each sentence it synthesises."""
    w = base._world(harness, tmp_path, *steps, **kw)
    w.synthesised = []
    voice = w.app._voice

    def synthesize(sentence: str, config: Any) -> bytes:
        w.synthesised.append(sentence)
        return MARK

    if voice is not None:
        voice._synthesize = synthesize
    return w


def _visible_replies(w: base.World) -> list[str]:
    """Every ``reply`` event the page's transcript would show."""
    return [e.data["text"] for e in w.h.events(base.REPLY)]


def _floor_taken(w: base.World) -> None:
    """The operator starts speaking: the ears thread's own handler (and barge-in)."""
    w.app._on_event(wire.SpeechStarted(item_id=ITEM))


def _floor_free(w: base.World) -> None:
    w.app._on_event(wire.SpeechStopped(item_id=ITEM))


def _replied(w: base.World, level: str = st.NORMAL) -> None:
    """An arrival of *level* and the turn the daemon starts for it, which replies."""
    w.live()
    w.arrive(level=level)
    w.h.clear()
    assert w.tick() == at.REPLIED


# ── the arrival words keep off the bus only on their own thread (review finding 5) ──


class _Recording:
    def __init__(self, sent: list[str]) -> None:
        self.sent = sent

    def publish(self, kind: str, data: Any = None) -> Any:
        self.sent.append(kind)
        return data
