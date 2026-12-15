"""Two threads that play at once open ONE player (review of D5, suspected finding 10).

D5 added a second caller of ``HostEndpoint.play``: the arrival tone, on the arrival voice
worker's thread, beside the voice's sentences on a turn's thread. The arrival audio checks
that nobody holds the floor and Gwen is not speaking before it plays, but a turn can begin
between that check and the play, and ``play`` read "no player yet" and spawned one with no
lock: two threads could each spawn a player, and the first one was left orphaned and
sounding. The open is now under its own lock; ``stop_playback`` (barge-in) never takes it.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from embodiment.audio.host import HostEndpoint
from tests.test_audio_host import _fake_which, _make_popen, _silence_frame

PLAYERS = {"aplay", "pw-play"}
#: How long the fake spawn takes: long enough that a second play() lands inside it.
SPAWN_S = 0.3


def _slow_player_popen(spawned: list[str]) -> Any:
    real = _make_popen()

    def popen(argv: list[str], **kwargs: Any) -> Any:
        if argv[0] in PLAYERS:
            spawned.append(argv[0])
            time.sleep(SPAWN_S)
        return real(argv, **kwargs)

    return popen


def test_two_threads_playing_at_once_spawn_one_player() -> None:
    spawned: list[str] = []
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_slow_player_popen(spawned)
    )
    start = threading.Barrier(2)

    def play() -> None:
        start.wait(5.0)
        endpoint.play(_silence_frame())

    threads = [threading.Thread(target=play) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
        assert spawned == ["aplay"]
    finally:
        endpoint.close(1.0)


def test_barge_in_does_not_wait_for_a_player_being_opened() -> None:
    spawned: list[str] = []
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_slow_player_popen(spawned)
    )
    opening = threading.Thread(target=lambda: endpoint.play(_silence_frame()))
    try:
        opening.start()
        deadline = time.monotonic() + 5.0
        while not spawned:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        started = time.monotonic()
        endpoint.stop_playback()
        assert time.monotonic() - started < SPAWN_S
        opening.join(10.0)
    finally:
        endpoint.close(1.0)
