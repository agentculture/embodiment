"""The remote endpoint pauses and resumes without losing a sentence (the barge-in decider).

A pause silences the peer with the ``response.interrupted`` clear and puts what the peer was
told to drop back in front of the queue; the resume sends on from there.
"""

from __future__ import annotations

import base64
import struct
import time
from typing import Any

import pytest

from embodiment.audio.remote import INTERRUPTED_EVENT_TYPE, RemoteEndpoint
from embodiment.audio.remote.common import _SLICE_SAMPLES
from tests.test_audio_remote_pacing import SECRET, Peer, _wait

AUDIO = "response.audio.delta"


def _numbered(slices: int) -> bytes:
    """*slices* 20 ms slices, slice ``i`` filled with the sample value ``i + 1``."""
    return b"".join(struct.pack("<h", i + 1) * _SLICE_SAMPLES for i in range(slices))


def _slice_numbers(events: list[dict[str, Any]]) -> list[int]:
    found = []
    for event in events:
        raw = base64.b64decode(event["delta"])
        found.append(struct.unpack("<h", raw[:2])[0] - 1)
    return found


def _split_at_clear(peer: Peer) -> tuple[list[dict], list[dict]]:
    events = [e for _, e in list(peer.events)]
    kinds = [e["type"] for e in events]
    at = kinds.index(INTERRUPTED_EVENT_TYPE)
    before = [e for e in events[:at] if e["type"] == AUDIO]
    after = [e for e in events[at + 1 :] if e["type"] == AUDIO]
    return before, after


@pytest.fixture
def connected() -> Any:
    endpoint = RemoteEndpoint(secret=SECRET, port=0)
    endpoint.attach()
    endpoint.start_capture(lambda frame: None)
    peer = Peer(endpoint)
    assert _wait(lambda: endpoint.status()["connected"])
    yield endpoint, peer
    peer.close()
    endpoint.close(2.0)


class TestPauseAndResume:
    def test_a_paused_reply_resumes_without_losing_a_slice(self, connected: Any) -> None:
        endpoint, peer = connected
        total = 60  # 1.2 s
        endpoint.play(_numbered(total))
        assert _wait(lambda: peer.audio_bytes() > 0)
        time.sleep(0.3)
        requeued = endpoint.pause_playback()
        assert requeued > 0
        sent_at_pause = len([k for k in peer.kinds() if k == AUDIO])
        time.sleep(0.4)
        # Paused: the clear went out, and no audio after it.
        assert peer.kinds().count(INTERRUPTED_EVENT_TYPE) == 1
        assert len([k for k in peer.kinds() if k == AUDIO]) <= sent_at_pause + 1
        assert endpoint.playing is True  # audio held for the resume
        assert endpoint.status()["paused"] is True

        endpoint.resume_playback()
        assert _wait(lambda: not endpoint.playing, seconds=5.0)
        before, after = _split_at_clear(peer)
        heard, resent = _slice_numbers(before), _slice_numbers(after)
        # In order, contiguous, to the end: nothing skipped.
        assert resent == list(range(resent[0], total))
        # It starts at or before the slice after the last one the peer had: no gap.
        assert resent[0] <= max(heard) + 1
        # Re-sent audio is bounded by what the peer could hold (lead + jitter, ~0.4 s).
        assert max(heard) - resent[0] + 1 <= 25
        status = endpoint.status()
        assert (status["pauses"], status["resumes"], status["paused"]) == (1, 1, False)

    def test_play_while_paused_queues_and_sends_nothing(self, connected: Any) -> None:
        endpoint, peer = connected
        endpoint.pause_playback()
        endpoint.play(_numbered(5))
        time.sleep(0.3)
        assert peer.audio_bytes() == 0
        assert endpoint.playing is True
        endpoint.resume_playback()
        assert _wait(lambda: peer.audio_bytes() == 5 * _SLICE_SAMPLES * 2)

    def test_a_stop_while_paused_discards_and_ends_the_pause(self, connected: Any) -> None:
        endpoint, peer = connected
        endpoint.play(_numbered(30))
        assert _wait(lambda: peer.audio_bytes() > 0)
        endpoint.pause_playback()
        assert endpoint.stop_playback() > 0
        assert endpoint.playing is False
        assert endpoint.status()["paused"] is False
        endpoint.play(_numbered(2))
        assert _wait(lambda: not endpoint.playing, seconds=3.0)
        _, after = _split_at_clear(peer)
        assert _slice_numbers(after)[-2:] == [0, 1]

    def test_pause_and_resume_are_idempotent_and_harmless_when_idle(self) -> None:
        endpoint = RemoteEndpoint(secret=SECRET, port=0)
        assert endpoint.resume_playback() == 0
        assert endpoint.pause_playback() == 0
        assert endpoint.pause_playback() == 0
        assert endpoint.playing is False
        assert endpoint.resume_playback() == 0
        assert endpoint.paused is False


class TestReviewN5:
    def test_a_peer_that_goes_takes_the_sent_tail_with_it(self, connected: Any) -> None:
        endpoint, peer = connected
        endpoint.play(_numbered(30))
        assert _wait(lambda: peer.audio_bytes() > 0)
        with endpoint._lock:
            assert endpoint._sent_tail
        peer.close()
        assert _wait(lambda: not endpoint.status()["connected"])
        with endpoint._lock:
            assert not endpoint._sent_tail

    def test_a_slice_a_pause_requeued_is_not_requeued_again_for_no_peer(self) -> None:
        import asyncio

        endpoint = RemoteEndpoint(secret=SECRET, port=0)
        endpoint.play(_numbered(2))
        taken = endpoint._take_playback_chunk()
        assert taken is not None
        chunk, generation = taken
        endpoint.pause_playback()  # puts the taken slice back in front
        queued = endpoint.status()["playback_queued_bytes"]
        asyncio.run(endpoint._requeue_for_peer(chunk, generation))
        assert endpoint.status()["playback_queued_bytes"] == queued
