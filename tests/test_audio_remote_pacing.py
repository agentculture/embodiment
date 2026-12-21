"""The remote endpoint's playback is paced to the peer's playout clock (device voice, d8).

Found in a real spoken turn through ``/api/ear``: the endpoint sent 4.6 s of a reply in
about 2 s and read ``playing`` false while the device was still sounding it, so the voice
recorded ``voice-pace-stalled``, and a barge-in could not cut audio already in the browser.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

import embodiment.voice as V
from embodiment.audio.endpoint import SAMPLE_RATE_HZ, SAMPLE_WIDTH_BYTES
from embodiment.audio.remote import INTERRUPTED_EVENT_TYPE, RemoteEndpoint
from embodiment.audio.remote.common import _PEER_JITTER_S, _PLAYBACK_LEAD_S
from embodiment.voice import Voice, VoiceConfig
from tests._voice_support import FakeBus

SECRET = "pacing-test-secret"  # nosec B105 - a test literal
BYTES_PER_S = SAMPLE_RATE_HZ * SAMPLE_WIDTH_BYTES


def _pcm(seconds: float) -> bytes:
    return b"\x01\x00" * int(SAMPLE_RATE_HZ * seconds)


class Peer:
    """A connected, authenticated browser stand-in that records what it receives."""

    def __init__(self, endpoint: RemoteEndpoint) -> None:
        from websockets.sync.client import connect

        self.events: list[tuple[float, dict[str, Any]]] = []
        self._ws_cm = connect(f"ws://127.0.0.1:{endpoint.bound_port}", open_timeout=5)
        self.ws = self._ws_cm.__enter__()
        self.ws.send(json.dumps({"type": "auth", "secret": SECRET}))
        assert json.loads(self.ws.recv(timeout=5))["type"] == "session.created"
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        try:
            for raw in self.ws:
                self.events.append((time.monotonic(), json.loads(raw)))
        except Exception:  # noqa: BLE001  # the socket closed
            return

    def audio_bytes(self) -> int:
        import base64

        return sum(
            len(base64.b64decode(e["delta"]))
            for _, e in list(self.events)
            if e["type"] == "response.audio.delta"
        )

    def kinds(self) -> list[str]:
        return [e["type"] for _, e in list(self.events)]

    def close(self) -> None:
        self._ws_cm.__exit__(None, None, None)


@pytest.fixture
def connected() -> Any:
    endpoint = RemoteEndpoint(secret=SECRET, port=0)
    endpoint.attach()
    endpoint.start_capture(lambda frame: None)
    peer = Peer(endpoint)
    deadline = time.monotonic() + 5
    while not endpoint.status()["connected"] and time.monotonic() < deadline:
        time.sleep(0.01)
    yield endpoint, peer
    peer.close()
    endpoint.close(2.0)


def _wait(predicate: Any, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class TestPacing:
    def test_sends_no_more_than_a_small_lead_ahead_of_playout(self, connected: Any) -> None:
        endpoint, peer = connected
        started = time.monotonic()
        endpoint.play(_pcm(2.0))
        time.sleep(0.6)
        elapsed = time.monotonic() - started
        sent_s = peer.audio_bytes() / BYTES_PER_S
        # Playout starts after the peer's jitter buffer; the sender may lead it a little.
        assert sent_s <= elapsed + _PLAYBACK_LEAD_S + 0.1, (sent_s, elapsed)
        assert sent_s >= 0.3, sent_s
        assert endpoint.playing is True

    def test_playing_lasts_until_the_estimated_playout_ends(self, connected: Any) -> None:
        endpoint, peer = connected
        started = time.monotonic()
        endpoint.play(_pcm(1.0))
        assert _wait(lambda: not endpoint.playing, seconds=5.0)
        ended = time.monotonic() - started
        assert ended >= 1.0, ended
        assert ended <= 1.0 + _PEER_JITTER_S + 0.4, ended
        assert peer.audio_bytes() == int(SAMPLE_RATE_HZ * 1.0) * SAMPLE_WIDTH_BYTES
        assert endpoint.status()["playing"] is False


class TestTheStopClearsThePeer:
    def test_one_interrupted_event_per_stop_and_none_when_idle(self, connected: Any) -> None:
        endpoint, peer = connected
        endpoint.stop_playback()  # nothing playing: nothing sent
        endpoint.play(_pcm(2.0))
        assert _wait(lambda: peer.audio_bytes() > 0)
        endpoint.stop_playback()
        endpoint.stop_playback()  # already stopped: nothing more
        assert _wait(lambda: INTERRUPTED_EVENT_TYPE in peer.kinds())
        time.sleep(0.3)
        assert peer.kinds().count(INTERRUPTED_EVENT_TYPE) == 1
        assert endpoint.status()["playback_clears_sent"] == 1
        assert endpoint.playing is False
        # Little was on the wire past the stop: the lead bounds what the peer must cancel.
        assert peer.audio_bytes() / BYTES_PER_S <= 0.2 + _PEER_JITTER_S + _PLAYBACK_LEAD_S + 0.2

    def test_audio_queued_after_a_stop_plays_normally(self, connected: Any) -> None:
        endpoint, peer = connected
        endpoint.play(_pcm(1.0))
        assert _wait(lambda: peer.audio_bytes() > 0)
        endpoint.stop_playback()
        assert _wait(lambda: INTERRUPTED_EVENT_TYPE in peer.kinds())
        before = peer.audio_bytes()
        endpoint.play(_pcm(0.3))
        assert endpoint.playing is True
        assert _wait(lambda: peer.audio_bytes() - before == int(SAMPLE_RATE_HZ * 0.3) * 2)
        kinds = peer.kinds()
        assert kinds.index(INTERRUPTED_EVENT_TYPE) < len(kinds) - 1
        assert kinds[-1] == "response.audio.delta"

    def test_a_stop_with_no_peer_sends_nothing(self) -> None:
        endpoint = RemoteEndpoint(secret=SECRET, port=0)
        endpoint.attach()
        try:
            endpoint.play(_pcm(0.2))
            endpoint.stop_playback()
            assert endpoint.status()["playback_clears_sent"] == 0
        finally:
            endpoint.close(2.0)


class TestAReplyThroughTheVoice:
    def test_a_normal_reply_records_no_pace_stall(self, connected: Any) -> None:
        endpoint, _peer = connected
        reply = _pcm(3.0)
        # The smallest stall bound (the 2 s floor): the old burst-then-false reported
        # playing false about 3 s before the voice's pacer had fed the reply.
        config = VoiceConfig(speech_deadline=0.1)
        voice = Voice(
            endpoint=endpoint, bus=FakeBus(), config=config, synthesize=lambda s, c: reply
        )
        try:
            voice.speak("One sentence.")
            assert _wait(lambda: not endpoint.playing, seconds=8.0)
            time.sleep(2.5)  # past the stall bound
            codes = [d.code for d in voice.degradations]
            assert V.VOICE_PACE_STALLED not in codes
        finally:
            voice.close(deadline=1.0)


class TestTheStopGeneration:
    """Review of PR 140: the generation is the one the chunk was taken in, a send that ends
    after a stop does not move the playout clock, and a clear is counted only when queued."""

    def test_a_stop_after_the_take_drops_the_chunk(self) -> None:
        import asyncio

        endpoint = RemoteEndpoint(secret=SECRET, port=0)
        endpoint.play(_pcm(0.1))
        chunk, generation = endpoint._take_playback_chunk()
        endpoint.stop_playback()
        assert asyncio.run(endpoint._pace(chunk, generation)) is False

    def test_a_send_that_ends_after_a_stop_leaves_the_clock(self) -> None:
        import asyncio

        endpoint = RemoteEndpoint(secret=SECRET, port=0)
        endpoint.play(_pcm(0.1))
        chunk, generation = endpoint._take_playback_chunk()

        class StopsDuringSend:
            async def send(self, message: str) -> None:
                del message  # the frame itself does not matter here
                endpoint.stop_playback()

        asyncio.run(endpoint._send_playback_chunk(StopsDuringSend(), chunk, generation))
        assert endpoint._playout_end == pytest.approx(0.0)
        assert endpoint.playing is False

    def test_a_clear_that_could_not_be_queued_is_not_counted(self) -> None:
        endpoint = RemoteEndpoint(secret=SECRET, port=0)
        endpoint._connection = object()  # a peer, but no loop to send on
        endpoint.play(_pcm(0.1))
        endpoint.stop_playback()
        assert endpoint.status()["playback_clears_sent"] == 0
