"""Part of the ``test_audio_remote`` suite: attacks more.

Split from ``tests/test_audio_remote.py``; helpers in ``tests/_audio_remote_support.py``.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from embodiment.audio import remote as rt
from embodiment.realtime import wire
from tests._audio_remote_support import (
    DEFAULT_SECRET,
    MARKER_SECRET,
    _authed_connect,
    _connect,
    _endpoint,
    _run,
    _wait_until,
)


class TestAttacks:

    def test_a_send_that_raises_is_counted_and_the_chunk_is_dropped_not_requeued(self) -> None:
        """The sender loop's third outcome, beside "no chunk" and "no peer": a
        peer that vanishes mid-send. The chunk is dropped (never re-queued —
        the peer is gone), ``send_errors`` counts it, nothing is reported as
        sent, and the loop goes on serving."""

        class _VanishedPeer:
            async def send(self, _frame: str) -> None:
                raise RuntimeError("connection is closed")

        ep = _endpoint()
        ep.attach()
        try:
            with ep._lock:
                ep._connection = _VanishedPeer()
            ep.play(b"\x00\x01" * 100)

            async def scenario() -> bool:
                return await _wait_until(lambda: ep.status()["send_errors"] == 1, timeout=2.0)

            assert _run(scenario()) is True
            status = ep.status()
            assert status["send_errors"] == 1
            assert status["playback_queued_bytes"] == 0
            assert status["playback_sent_bytes"] == 0
        finally:
            with ep._lock:
                ep._connection = None
            ep.close(2.0)

    def test_mute_drops_frames_before_they_reach_on_frame(self) -> None:
        ep = _endpoint()
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.mute(True)
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send(wire.encode_audio_append(b"should-be-muted"))
                    await asyncio.sleep(0.1)
                finally:
                    await ws.close()

            _run(scenario())
            assert received == []
            assert ep.status()["frames_muted_dropped"] == 1
        finally:
            ep.close(2.0)

    def test_second_connection_is_refused_while_one_is_active(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import InvalidStatus

                first = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await _wait_until(lambda: ep.status()["connected"] is True)
                    with pytest.raises(InvalidStatus) as excinfo:
                        await _connect(ep.bound_port)
                    assert excinfo.value.response.status_code == 503
                finally:
                    await first.close()

            _run(scenario())
            assert ep.status()["rejected_busy_count"] == 1
        finally:
            ep.close(2.0)

    def test_second_connection_is_refused_even_mid_authentication(self) -> None:
        """A second dial-in is refused even before the FIRST has authenticated —
        the pending-auth guard, not just the post-auth ``connected`` check."""
        ep = _endpoint(auth_deadline=2.0)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import InvalidStatus

                first = await _connect(ep.bound_port)  # handshake only, no auth sent yet
                try:
                    await asyncio.sleep(0.1)  # let process_request's pending flag land
                    with pytest.raises(InvalidStatus) as excinfo:
                        await _connect(ep.bound_port)
                    assert excinfo.value.response.status_code == 503
                finally:
                    await first.close()

            _run(scenario())
            assert ep.status()["rejected_busy_count"] == 1
        finally:
            ep.close(2.0)

    def test_close_before_attach_is_a_harmless_noop(self) -> None:
        ep = _endpoint()
        report = ep.close(1.0)
        assert report.capture_thread_stopped is True
        assert report.samples_discarded == 0

    def test_close_is_idempotent(self) -> None:
        ep = _endpoint()
        ep.attach()
        first = ep.close(2.0)
        second = ep.close(2.0)
        assert first == second

    def test_close_honours_its_deadline_and_reports_elapsed(self) -> None:
        ep = _endpoint()
        ep.attach()
        report = ep.close(3.0)
        assert report.elapsed_s < 3.0
        assert report.capture_thread_stopped is True
        assert report.writer_thread_stopped is True

    def test_detach_then_reattach_works(self) -> None:
        ep = _endpoint()
        ep.attach()
        ep.detach()
        ep.attach()
        try:
            assert ep.status()["attached"] is True
        finally:
            ep.close(2.0)

    def test_bind_failure_on_an_already_bound_port_is_recorded_never_raised(self) -> None:
        holder = _endpoint()
        holder.attach()
        try:
            port = holder.bound_port
            second = rt.RemoteEndpoint(secret=DEFAULT_SECRET, host="127.0.0.1", port=port)
            second.attach()
            try:
                status = second.status()
                assert status["degradation"] is not None
                assert status["degradation"]["code"] == rt.DEGRADED_BIND_FAILED
            finally:
                second.close(2.0)
        finally:
            holder.close(2.0)

    def test_play_before_attach_and_after_close_are_both_harmless(self) -> None:
        ep = _endpoint()
        ep.play(b"\x00\x00")  # before attach
        ep.attach()
        ep.close(2.0)
        ep.play(b"\x00\x00")  # after close
        assert ep.status()["playback_queued_bytes"] == 0

    def test_start_capture_stop_capture_toggle_does_not_crash_mid_stream(self) -> None:
        ep = _endpoint()
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send(wire.encode_audio_append(b"one"))
                    await _wait_until(lambda: len(received) == 1)
                    ep.stop_capture()
                    await ws.send(wire.encode_audio_append(b"two"))
                    await asyncio.sleep(0.1)
                    ep.start_capture(received.append)
                    await ws.send(wire.encode_audio_append(b"three"))
                    await _wait_until(lambda: len(received) == 2)
                finally:
                    await ws.close()

            _run(scenario())
            assert received == [b"one", b"three"]
        finally:
            ep.close(2.0)

    def test_on_frame_callback_that_raises_never_kills_the_reader(self) -> None:
        ep = _endpoint()

        def boom(_frame: bytes) -> None:
            raise RuntimeError("boom")

        ep.start_capture(boom)
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send(wire.encode_audio_append(b"x"))
                    await ws.send(wire.encode_audio_append(b"y"))
                    await asyncio.sleep(0.2)
                finally:
                    await ws.close()

            _run(scenario())
            assert ep.status()["callback_errors"] == 2
        finally:
            ep.close(2.0)

    def test_status_is_json_serialisable_and_never_raises(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:
            json.dumps(ep.status())  # must not raise
        finally:
            report = ep.close(2.0)
            json.dumps(report.to_dict())

    def test_no_marker_string_leaks_anywhere_in_status_or_degradation(self) -> None:
        ep = rt.RemoteEndpoint(secret=MARKER_SECRET, host="127.0.0.1", port=0)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                ws = await _authed_connect(ep.bound_port, "totally-wrong")
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError):
                    await asyncio.wait_for(pending, timeout=2.0)

            _run(scenario())
            blob = json.dumps(ep.status())
            assert MARKER_SECRET not in blob
        finally:
            ep.close(2.0)
