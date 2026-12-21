"""Part of the ``test_audio_remote`` suite: attacks.

Split from ``tests/test_audio_remote.py``; helpers in ``tests/_audio_remote_support.py``.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from embodiment.audio import remote as rt
from embodiment.realtime import wire
from tests._audio_remote_support import (
    DEFAULT_SECRET,
    _authed_connect,
    _connect_with_url_secret,
    _endpoint,
    _run,
    _wait_until,
)

# ── Attacks: the wave-1-lesson checklist ─────────────────────────────────────


class TestAttacks:
    def test_malformed_json_frame_is_counted_never_raises_never_kills_connection(self) -> None:
        ep = _endpoint()
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send("not json at all {{{")
                    await ws.send(json.dumps(["not", "an", "object"]))
                    await ws.send(json.dumps({"type": "input_audio_buffer.append"}))  # no audio
                    await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": 5}))
                    await ws.send(
                        json.dumps({"type": "input_audio_buffer.append", "audio": "not-b64!!"})
                    )
                    # connection must still be alive after all that garbage:
                    await ws.send(wire.encode_audio_append(b"ok"))
                    await _wait_until(lambda: len(received) == 1)
                finally:
                    await ws.close()

            _run(scenario())
            assert received == [b"ok"]
            status = ep.status()
            assert status["frames_malformed"] >= 4
        finally:
            ep.close(2.0)

    def test_unknown_event_type_is_counted_not_fatal(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send(json.dumps({"type": "response.create"}))
                    await ws.send(json.dumps({"type": "conversation.item.create"}))
                    await asyncio.sleep(0.1)
                finally:
                    await ws.close()

            _run(scenario())
            assert ep.status()["unknown_frames"] == 2
        finally:
            ep.close(2.0)

    def test_binary_frame_and_bad_utf8_do_not_raise(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send(b"\xff\xfe\x00\x01binary-garbage")
                    await ws.send(wire.encode_audio_append(b"still-alive"))
                    await asyncio.sleep(0.1)
                finally:
                    await ws.close()

            _run(scenario())
            assert ep.status()["frames_malformed"] >= 1
        finally:
            ep.close(2.0)

    def test_10k_char_secret_and_bidi_control_chars_in_the_auth_message_do_not_crash(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:
            hostile = "x" * 10_000 + "\u202e\u0085 " + "'; DROP TABLE--"

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                ws = await _authed_connect(ep.bound_port, hostile)
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError) as excinfo:
                    await asyncio.wait_for(pending, timeout=2.0)
                assert excinfo.value.rcvd.code == 1008

            _run(scenario())
            status = ep.status()
            assert hostile not in json.dumps(status)
        finally:
            ep.close(2.0)

    def test_long_secret_query_param_does_not_crash_the_gate(self) -> None:
        """A query string within the transport's own request-line cap (see the
        sibling test below for what happens past that cap) still reaches
        ``process_request`` and must not crash it."""
        ep = _endpoint(auth_deadline=0.3)
        ep.attach()
        try:
            hostile = "y" * 2000 + "\u202e\u0085 " + "'; DROP TABLE--"

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                ws = await _connect_with_url_secret(ep.bound_port, hostile)
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError):
                    await asyncio.wait_for(pending, timeout=2.0)

            _run(scenario())
            status = ep.status()
            assert hostile not in json.dumps(status)
            assert status["secret_in_url_count"] == 1
        finally:
            ep.close(2.0)

    def test_10k_char_secret_query_param_is_refused_by_the_transports_own_uri_cap(self) -> None:
        """Found while attacking: a 10k-char query string never reaches this
        module's code at all — ``websockets``' own HTTP layer refuses a
        request line over 8192 bytes with a 414 before ``process_request``
        runs. A defense-in-depth finding, not a defect: documented here so it
        is not mistaken for an untested path."""
        ep = _endpoint()
        ep.attach()
        try:
            hostile = "z" * 10_000

            async def scenario() -> None:
                from websockets.exceptions import InvalidStatus

                with pytest.raises(InvalidStatus) as excinfo:
                    await _connect_with_url_secret(ep.bound_port, hostile)
                assert excinfo.value.response.status_code == 414

            _run(scenario())
        finally:
            ep.close(2.0)

    def test_path_separators_and_dotdot_in_path_do_not_crash_process_request(self) -> None:
        ep = _endpoint(auth_deadline=0.3)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.asyncio.client import connect as ws_connect
                from websockets.exceptions import ConnectionClosedError

                url = f"ws://127.0.0.1:{ep.bound_port}/../../etc/passwd?x=../../y"
                ws = await asyncio.wait_for(ws_connect(url, open_timeout=5.0), timeout=5.0)
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError):
                    await asyncio.wait_for(pending, timeout=2.0)

            _run(scenario())
        finally:
            ep.close(2.0)

    def test_repeated_call_ten_thousand_times_stays_bounded(self) -> None:
        ep = _endpoint()
        for _ in range(10_000):
            ep.mute(True)
            ep.mute(False)
        assert ep.muted is False
        # Never attached: play() before attach must be a harmless no-op, not a crash.
        for _ in range(1000):
            ep.play(b"\x00\x00")
        ep.close(2.0)

    def test_play_overflow_refuses_new_chunk_never_drops_queued_audio(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:
            limit = int(rt._PLAYBACK_BUFFER_SECONDS * 24000) * 2
            big = b"\x00\x01" * (limit // 2)
            ep.play(big)  # fills the buffer exactly
            before = ep.status()["playback_queued_bytes"]
            ep.play(b"\x00\x01" * 100)  # one more sample-pair chunk: must overflow
            after = ep.status()
            assert after["playback_overflow_count"] == 1
            assert after["playback_queued_bytes"] == before
        finally:
            ep.close(2.0)

    def test_stop_playback_is_idempotent_and_returns_zero_with_nothing_queued(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:
            assert ep.stop_playback() == 0
            assert ep.stop_playback() == 0
        finally:
            ep.close(2.0)

    def test_stop_playback_discards_queued_samples_and_counts_them(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:
            ep.play(b"\x00\x01" * 4800)  # 4800 samples queued, no peer to drain to
            discarded = ep.stop_playback()
            assert discarded == 4800
            assert ep.status()["playback_stop_discarded_total"] == 4800
        finally:
            ep.close(2.0)

    def test_play_reaches_a_connected_browser_as_response_audio_delta(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> list[dict[str, Any]]:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                events: list[dict[str, Any]] = []
                try:
                    created = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                    events.append(created)
                    ep.play(b"\x11\x22\x33\x44")
                    delta = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                    events.append(delta)
                finally:
                    await ws.close()
                return events

            events = _run(scenario())
            assert events[0]["type"] == "session.created"
            assert events[1]["type"] == "response.audio.delta"
            assert base64.b64decode(events[1]["delta"]) == b"\x11\x22\x33\x44"
        finally:
            ep.close(2.0)
