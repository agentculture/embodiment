"""The lobes realtime ears — driven against a real socket, never a mock.

Every non-live test here runs a fake gateway in-process: a stdlib
``http.server`` for keyless ``GET /capabilities`` and a ``websockets``
server on ``127.0.0.1:0`` for ``/v1/realtime``. Real frames, real handshake
failures, real drops — just fast and hermetic.

No ``pytest-asyncio`` in this repo's dev set, so each async body runs under an
explicit ``asyncio.run``."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from embodiment.realtime import client as rtc
from embodiment.realtime import wire
from tests._realtime_client_support import (
    FIXTURE,
    MARKER_KEY,
    Rig,
    capabilities,
    codes,
    run,
)

# ── a live-shaped session over a real socket ─────────────────────────────────


class TestSession:
    def test_connect_reaches_session_created_and_declares_the_config(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> None:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    assert await ears.connect() is True
                    assert ears.connected is True
                    assert ears.degraded is False
                    first = await anext(aiter(ears.events()))
                    assert isinstance(first, wire.SessionCreated)
                    await ears.close()

            run(go())
            assert "aec_mode=aec" in rig.seen_paths[0]
            assert "language=he" in rig.seen_paths[0]
            assert "turn_detection=server_vad" in rig.seen_paths[0]

    def test_the_bearer_rides_the_handshake_header(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> None:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    await ears.close()

            run(go())
            assert rig.seen_authorization[-1] == f"Bearer {MARKER_KEY}"

    def test_audio_arrives_as_base64_append_events(self) -> None:
        pcm = bytes(range(256)) * 8
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> None:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    ears.send_audio(pcm)
                    for _ in range(200):
                        if rig.received:
                            break
                        await asyncio.sleep(0.01)
                    await ears.close()

            run(go())
        assert rig.received, "no audio frame reached the server"
        event = rig.received[0]
        assert event["type"] == "input_audio_buffer.append"
        assert base64.b64decode(event["audio"], validate=True) == pcm

    def test_the_server_never_receives_an_arming_event(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> None:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    ears.send_audio(b"\x00\x01" * 100)
                    await asyncio.sleep(0.15)
                    await ears.close()

            run(go())
        for raw in rig.raw_received:
            assert "response.create" not in raw
            assert "conversation.item.create" not in raw

    def test_a_server_error_event_is_recorded_and_still_delivered(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await ws.send(FIXTURE("error_vad_unavailable.json"))
            await asyncio.sleep(0.3)

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    seen = []
                    async for event in ears.events():
                        seen.append(event)
                        if isinstance(event, wire.ServerError):
                            break
                    await ears.close()
                    assert isinstance(seen[-1], wire.ServerError)
                    return ears

            ears = run(go())
        assert codes(ears) == [rtc.SERVER_ERROR]
        assert "vad_unavailable" in ears.degradations[0].reason

    def test_finding15_a_thousand_server_errors_are_one_record_and_a_count(self) -> None:
        """Review finding 15: `_degradations` was uncapped and every server
        error appended a record; a gateway with STT down emits one per turn,
        and `status()` serialised them all. One record per session for the
        code, the magnitude on a counter, and the ledger itself bounded."""
        error = FIXTURE("error_vad_unavailable.json")

        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            for _ in range(1000):
                await ws.send(error)
            await asyncio.sleep(0.5)

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    seen = 0
                    async for event in ears.events():
                        if isinstance(event, wire.ServerError):
                            seen += 1
                            if seen == 1000:
                                break
                    await ears.close()
                    return ears

            ears = run(go())
        status = ears.status()
        assert codes(ears).count(rtc.SERVER_ERROR) == 1
        assert status["server_errors"] == 1000
        assert len(status["degradations"]) <= rtc.MAX_DEGRADATIONS
        assert len(json.dumps(status)) < 4096

    def test_finding15_the_ledger_is_bounded_and_evictions_are_counted(self) -> None:
        """A degradation the ledger could not keep is still a number the host
        sees: nothing degrades silently (C3)."""
        ears = rtc.RealtimeEars(rtc.RealtimeConfig())
        for i in range(rtc.MAX_DEGRADATIONS + 25):
            ears._record("realtime-test-flood", f"record {i}")
        assert len(ears.degradations) == rtc.MAX_DEGRADATIONS
        assert ears.status()["degradations_evicted"] == 25
        # The newest records are the ones kept.
        assert ears.degradations[-1].reason.endswith(str(rtc.MAX_DEGRADATIONS + 24))

    def test_a_malformed_server_frame_records_once_and_the_session_survives(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await ws.send("{not json at all")
            await ws.send(FIXTURE("speech_started.json"))
            await asyncio.sleep(0.3)

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    seen = []
                    async for event in ears.events():
                        seen.append(event)
                        if isinstance(event, wire.SpeechStarted):
                            break
                    await ears.close()
                    assert isinstance(seen[-1], wire.SpeechStarted)
                    return ears

            ears = run(go())
        assert codes(ears) == [rtc.FRAME_MALFORMED]

    def test_a_mid_session_drop_records_once_and_leaves_the_caller_running(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await ws.close(code=1011, reason="bridge died")

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    seen = [event async for event in ears.events()]
                    # The iterator ENDED; it did not raise.
                    assert isinstance(seen[0], wire.SessionCreated)
                    assert ears.connected is False
                    # The caller is still running: it can still ask, and close.
                    assert ears.status()["connected"] is False
                    await ears.close()
                    return ears

            ears = run(go())
        assert codes(ears) == [rtc.SESSION_DROPPED]

    def test_send_audio_after_a_drop_is_recorded_not_raised(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await ws.close(code=1011, reason="bridge died")

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    async for _ in ears.events():
                        pass
                    assert ears.send_audio(b"\x00\x01" * 10) is False
                    await ears.close()
                    return ears

            ears = run(go())
        assert codes(ears).count(rtc.SESSION_DROPPED) == 1
        assert rtc.NOT_CONNECTED in codes(ears)

    def test_events_before_connect_is_an_empty_stream_not_a_crash(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> rtc.RealtimeEars:
                ears = rtc.RealtimeEars(rig.config())
                seen = [e async for e in ears.events()]
                assert seen == []
                return ears

            ears = run(go())
        assert codes(ears) == [rtc.NOT_CONNECTED]


# ── backpressure ─────────────────────────────────────────────────────────────


class TestBackpressure:
    def test_a_stalled_socket_bounds_the_queue_and_counts_the_drops(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await asyncio.sleep(1.5)  # never reads: the writer will stall

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(
                        rig.config(realtime_url=rig.ws_origin(), max_queue_bytes=4800)
                    )
                    await ears.connect()
                    chunk = b"\x00" * 1600
                    for _ in range(200):
                        ears.send_audio(chunk)
                    assert ears.queued_bytes <= 4800
                    await ears.close()
                    return ears

            ears = run(go())
        assert ears.dropped_frames > 0
        assert ears.dropped_bytes >= ears.dropped_frames * 1600
        assert rtc.AUDIO_DROPPED in codes(ears)
        assert ears.status()["dropped_frames"] == ears.dropped_frames

    def test_the_drop_record_is_recorded_exactly_once_however_many_drops(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await asyncio.sleep(1.5)

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(
                        rig.config(realtime_url=rig.ws_origin(), max_queue_bytes=4800)
                    )
                    await ears.connect()
                    for _ in range(500):
                        ears.send_audio(b"\x00" * 1600)
                    await ears.close()
                    return ears

            ears = run(go())
        assert codes(ears).count(rtc.AUDIO_DROPPED) == 1
        assert ears.dropped_frames > 1

    def test_the_oldest_frame_is_the_one_dropped(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config(max_queue_bytes=40))
            ears._queue.append(b"oldest" + b"\x00" * 14)  # 20 bytes
            ears._queued_bytes = 20
            ears.send_audio(b"middle" + b"\x00" * 14)
            ears.send_audio(b"newest" + b"\x00" * 14)
            assert ears.queued_bytes <= 40
            assert not any(frame.startswith(b"oldest") for frame in ears._queue)
            assert any(frame.startswith(b"newest") for frame in ears._queue)

    def test_a_frame_larger_than_the_whole_bound_is_refused_not_looped(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config(max_queue_bytes=100))
            assert ears.send_audio(b"\x00" * 5000) is False
            assert ears.queued_bytes == 0

    def test_empty_and_non_bytes_audio_never_raise(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert ears.send_audio(b"") is True
            assert ears.send_audio("not bytes") is False  # type: ignore[arg-type]
            assert ears.send_audio(None) is False  # type: ignore[arg-type]
            assert rtc.AUDIO_NOT_BYTES in codes(ears)
