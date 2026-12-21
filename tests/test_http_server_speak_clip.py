"""Part of the `test_http_server` tests (split by theme; helpers in `_http_server_support`)."""

from __future__ import annotations

import http.client
import json
import socket
import time
from typing import Any, Optional

import pytest

from embodiment.bus import Bus
from embodiment.http import server as s
from tests._http_server_support import (
    MARKER_SECRET,
    PUBLIC_HOST,
    SYNTHETIC_REPLY,
    Harness,
    _Asserted,
    build,
    read_stream,
    read_until,
)


class TestClipRoute:
    def clip_headers(self, h: Harness, **extra: Optional[str]) -> dict[str, str]:
        return h.headers(Content_Type="audio/webm;codecs=opus", **extra)

    def test_a_clip_reaches_the_callable_with_its_bytes_and_declared_duration(self) -> None:
        seen: list[tuple[bytes, Optional[float]]] = []

        def clip(audio: bytes, declared: Optional[float]) -> dict[str, Any]:
            seen.append((audio, declared))
            return {"ok": True, "transcript": "synthetic words", "reply": SYNTHETIC_REPLY}

        built = build(controls=s.Controls(clip=clip))
        try:
            data = b"\x1aE\xdf\xa3" + b"synthetic" * 100
            status, body = built.request(
                "POST",
                "/api/clip",
                body=data,
                hdrs=self.clip_headers(built, X_Clip_Duration_S="2.5"),
            )
            payload = json.loads(body)
            assert status == 200
            assert seen == [(data, 2.5)]
            assert payload["transcript"] == "synthetic words"
            assert payload["reply"] == SYNTHETIC_REPLY
            assert payload["ok"] is True
        finally:
            built.server.shutdown(2.0)

    @pytest.mark.parametrize(
        ("extra", "args"),
        [
            ({}, ()),
            ({"X_Conversation": "c1"}, ("c1",)),
            ({"X_Clip_Origin": "recorded"}, (None, "recorded")),
            ({"X_Conversation": "c1", "X_Clip_Origin": "uploaded"}, ("c1", "uploaded")),
            ({"X_Clip_At": "1792800000123"}, (None, None, 1792800000.123)),
            ({"X_Clip_At": "soon"}, ()),
        ],
    )
    def test_the_conversation_and_origin_headers_reach_the_callable(
        self, extra: dict, args: tuple
    ) -> None:
        """d5 adds the conversation, d7 the clip's origin; neither is sent unasked."""
        seen: list[tuple] = []
        built = build(
            controls=s.Controls(clip=lambda a, d, *rest: seen.append(rest) or {"ok": True})
        )
        try:
            status, _ = built.request(
                "POST", "/api/clip", body=b"abc", hdrs=self.clip_headers(built, **extra)
            )
            assert status == 200
            assert seen == [args]
        finally:
            built.server.shutdown(2.0)

    @pytest.mark.parametrize("raw", ["soon", "nan", "inf", "-3", ""])
    def test_an_unusable_duration_header_is_ignored(self, raw: str) -> None:
        seen: list[Optional[float]] = []
        built = build(controls=s.Controls(clip=lambda a, d: seen.append(d) or {"ok": True}))
        try:
            status, _ = built.request(
                "POST",
                "/api/clip",
                body=b"abc",
                hdrs=self.clip_headers(built, X_Clip_Duration_S=raw),
            )
            assert status == 200
            assert seen == [None]
        finally:
            built.server.shutdown(2.0)

    def test_a_clip_over_its_byte_cap_is_413_before_any_callable_runs(self) -> None:
        calls: list[Any] = []
        built = build(
            controls=s.Controls(clip=lambda a, d: calls.append(a) or {"ok": True}),
            clip_max_bytes=1024,
        )
        try:
            conn = http.client.HTTPConnection("127.0.0.1", built.port, timeout=5)
            # Declare far more than the cap and send none of it: the refusal must not wait.
            conn.putrequest("POST", "/api/clip")
            for name, value in self.clip_headers(built, Content_Length="999999").items():
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()
            assert response.status == 413
            assert json.loads(response.read())["code"] == s.BODY_TOO_LARGE_CODE
            conn.close()
            assert calls == []
        finally:
            built.server.shutdown(2.0)

    def test_the_default_cap_is_the_text_layers_byte_cap(self) -> None:
        from embodiment.daemon import text_turns as tt

        assert s.ServerConfig().clip_max_bytes == tt.MAX_CLIP_BYTES

    def test_a_clip_with_no_content_length_is_411_before_the_callable(self) -> None:
        calls: list[Any] = []
        built = build(controls=s.Controls(clip=lambda a, d: calls.append(a) or {"ok": True}))
        try:
            sock = socket.create_connection(("127.0.0.1", built.port), timeout=5)
            head = "\r\n".join(
                [
                    "POST /api/clip HTTP/1.1",
                    f"Host: 127.0.0.1:{built.port}",
                    f"Authorization: Bearer {MARKER_SECRET}",
                    "Transfer-Encoding: chunked",
                    "",
                    "3\r\nabc\r\n0\r\n\r\n",
                ]
            )
            sock.sendall(head.encode())
            raw = b""
            while chunk := sock.recv(4096):
                raw += chunk
            reply = raw.decode("utf-8", "replace")
            sock.close()
            assert reply.startswith("HTTP/1.1 411")
            assert s.LENGTH_REQUIRED_CODE in reply
            assert calls == []
        finally:
            built.server.shutdown(2.0)

    def test_a_truncated_upload_is_a_400_not_a_hang(self) -> None:
        calls: list[Any] = []
        built = build(controls=s.Controls(clip=lambda a, d: calls.append(a) or {"ok": True}))
        try:
            sock = socket.create_connection(("127.0.0.1", built.port), timeout=5)
            head = "\r\n".join(
                [
                    "POST /api/clip HTTP/1.1",
                    f"Host: 127.0.0.1:{built.port}",
                    f"Authorization: Bearer {MARKER_SECRET}",
                    "Content-Length: 100",
                    "",
                    "only-ten-b",
                ]
            )
            sock.sendall(head.encode())
            sock.shutdown(socket.SHUT_WR)
            reply = sock.recv(4096).decode("utf-8", "replace")
            sock.close()
            assert reply.startswith("HTTP/1.1 400")
            assert calls == []
        finally:
            built.server.shutdown(2.0)

    def test_a_clip_refusal_from_the_text_layer_keeps_its_status(self) -> None:
        refusal = {"ok": False, "code": "refused-clip-unsupported", "http_status": 415}
        built = build(controls=s.Controls(clip=lambda a, d: refusal))
        try:
            status, body = built.request(
                "POST", "/api/clip", body=b"abc", hdrs=self.clip_headers(built)
            )
            assert status == 415
            assert json.loads(body)["code"] == "refused-clip-unsupported"
        finally:
            built.server.shutdown(2.0)

    def test_an_unguarded_clip_is_refused_before_reading(self) -> None:
        calls: list[Any] = []
        built = build(controls=s.Controls(clip=lambda a, d: calls.append(a) or {"ok": True}))
        try:
            status, _ = built.request(
                "POST", "/api/clip", body=b"abc", hdrs=self.clip_headers(built, Authorization=None)
            )
            assert status == 401
            assert calls == []
        finally:
            built.server.shutdown(2.0)


class TestAReplyEventPassesTheStreamProjection:
    def test_a_reply_with_a_turn_serial_streams_and_a_secret_in_it_is_dropped(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            assert response.status == 200
            bus.publish("reply", {"text": SYNTHETIC_REPLY, "turn_serial": 3})
            bus.publish("reply", {"text": f"leak {MARKER_SECRET}", "turn_serial": 4})
            seen = read_until(response, SYNTHETIC_REPLY, seconds=3.0)
            assert "event: reply" in seen
            assert MARKER_SECRET not in read_stream(response, seconds=0.5) + seen
            conn.close()
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)


class TestAnAccessAdmittedStreamEndsAtTokenExpiry:
    def access_stream(
        self, built: Harness
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        return built.open_stream(
            hdrs=built.headers(Host=PUBLIC_HOST, Cf_Access_Jwt_Assertion="SYNTHETIC-TOKEN")
        )

    def test_the_stream_closes_within_one_heartbeat_after_exp(self) -> None:
        bus = Bus()
        exp = time.time() + 1.0
        verifier = lambda token: _Asserted(valid=True, expires_at=exp)  # noqa: E731
        built = build(
            bus=bus, public_hostname=PUBLIC_HOST, assertion_verifier=verifier, keepalive_s=0.2
        )
        try:
            conn, response = self.access_stream(built)
            assert response.status == 200
            read_until(response, ": stream open", seconds=2.0)
            # read to EOF; the server must end the stream on its own
            rest = read_until(response, "NEVER-APPEARS", seconds=5.0)
            ended_at = time.time()
            assert s.STREAM_EXPIRED_REASON in rest
            assert response.fp.readline() == b""  # type: ignore[union-attr]
            assert ended_at - exp < built.server.config.keepalive_s + 0.5
            assert built.server.status()["streams_expired"] == 1
            conn.close()
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_an_already_expired_assertion_ends_the_stream_at_once(self) -> None:
        bus = Bus()
        verifier = lambda token: _Asserted(valid=True, expires_at=time.time() - 5)  # noqa: E731
        built = build(bus=bus, public_hostname=PUBLIC_HOST, assertion_verifier=verifier)
        try:
            conn, response = self.access_stream(built)
            body = read_until(response, "NEVER-APPEARS", seconds=3.0)
            assert s.STREAM_EXPIRED_REASON in body
            conn.close()
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_without_an_exp_the_stream_closes_at_the_conservative_cap(self) -> None:
        bus = Bus()
        verifier = lambda token: _Asserted(valid=True)  # noqa: E731
        built = build(
            bus=bus,
            public_hostname=PUBLIC_HOST,
            assertion_verifier=verifier,
            access_stream_max_s=0.6,
        )
        try:
            conn, response = self.access_stream(built)
            started = time.monotonic()
            body = read_until(response, "NEVER-APPEARS", seconds=5.0)
            assert s.STREAM_EXPIRED_REASON in body
            assert time.monotonic() - started < 3.0
            conn.close()
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_a_secret_admitted_stream_has_no_expiry(self) -> None:
        bus = Bus()
        built = build(bus=bus, access_stream_max_s=0.2)
        try:
            conn, response = built.open_stream()
            body = read_stream(response, seconds=1.0)
            assert s.STREAM_EXPIRED_REASON not in body
            assert built.server.status()["streams_expired"] == 0
            conn.close()
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_an_expired_stream_frees_its_slot(self) -> None:
        bus = Bus()
        verifier = lambda token: _Asserted(valid=True, expires_at=time.time() + 0.3)  # noqa: E731
        built = build(
            bus=bus, public_hostname=PUBLIC_HOST, assertion_verifier=verifier, max_streams=1
        )
        try:
            conn, response = self.access_stream(built)
            read_until(response, "NEVER-APPEARS", seconds=3.0)
            conn.close()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and built.server.status()["streams_open"]:
                time.sleep(0.05)
            assert built.server.status()["streams_open"] == 0
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)
