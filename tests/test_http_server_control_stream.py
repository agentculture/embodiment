"""Part of the `test_http_server` tests (split by theme; helpers in `_http_server_support`)."""

from __future__ import annotations

import http.client
import json
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.bus import Bus
from embodiment.http import server as s
from tests import _http_server_support as _support
from tests._http_server_support import MARKER_SPEECH, Harness, build, read_stream, read_until

dist = _support.dist
harness = _support.harness

# ── static serving ───────────────────────────────────────────────────────────


class TestStatic:
    def test_the_index_is_served_at_the_root(self, harness: Harness) -> None:
        status, body = harness.request("GET", "/", hdrs=harness.headers())
        assert status == 200
        assert b"<!doctype html>" in body

    def test_an_asset_is_served_with_its_content_type(self, harness: Harness) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", harness.port, timeout=5)
        try:
            conn.request("GET", "/assets/app.js", headers=harness.headers())
            response = conn.getresponse()
            body = response.read()
            assert response.status == 200
            assert response.getheader("Content-Type") == "text/javascript; charset=utf-8"
            assert response.getheader("X-Content-Type-Options") == "nosniff"
            assert b"hello" in body
        finally:
            conn.close()

    @pytest.mark.parametrize(
        "path",
        [
            "/assets/../../../etc/passwd",
            "/assets/..%2f..%2f..%2fetc%2fpasswd",
            "/assets/%2e%2e/%2e%2e/secret.txt",
            "/../secret.txt",
            "//etc/passwd",
            "/assets/./../../secret.txt",
            "/assets/.%00./secret.txt",
        ],
    )
    def test_traversal_is_refused(self, harness: Harness, dist: Path, path: str) -> None:
        (dist.parent / "secret.txt").write_text("PLANTED-OUTSIDE-DIST", encoding="utf-8")
        status, body = harness.request("GET", path, hdrs=harness.headers())
        assert status in (403, 404), path
        assert b"PLANTED-OUTSIDE-DIST" not in body

    def test_a_symlink_out_of_dist_is_refused(self, harness: Harness, dist: Path) -> None:
        (dist.parent / "secret.txt").write_text("PLANTED-OUTSIDE-DIST", encoding="utf-8")
        (dist / "assets" / "escape.txt").symlink_to(dist.parent / "secret.txt")
        status, body = harness.request("GET", "/assets/escape.txt", hdrs=harness.headers())
        assert status in (403, 404)
        assert b"PLANTED-OUTSIDE-DIST" not in body

    def test_an_unknown_path_is_a_404(self, harness: Harness) -> None:
        status, _ = harness.request("GET", "/nope/nowhere", hdrs=harness.headers())
        assert status == 404

    def test_a_directory_is_not_listed(self, harness: Harness) -> None:
        status, body = harness.request("GET", "/assets/", hdrs=harness.headers())
        assert status in (403, 404)
        assert b"app.js" not in body

    def test_static_needs_no_credential(self, harness: Harness) -> None:
        status, _ = harness.request("GET", "/", hdrs={"Host": f"127.0.0.1:{harness.port}"})
        assert status == 200


# ── the control API ──────────────────────────────────────────────────────────


class TestControlApi:
    def test_an_unbound_control_answers_503_and_records(self, harness: Harness) -> None:
        status, body = harness.request("POST", "/api/voice/start", hdrs=harness.headers())
        assert status == 503
        assert s.CONTROL_UNBOUND_CODE.encode() in body
        counts = harness.server.status()["degradation_counts"]
        assert counts[s.CONTROL_UNBOUND_CODE] == 1

    def test_start_and_stop_reach_their_callables(self) -> None:
        calls: list[str] = []
        controls = s.Controls(
            start_voice=lambda: (calls.append("start"), {"state": "listening"})[1],
            stop_voice=lambda: (calls.append("stop"), {"state": "idle"})[1],
        )
        built = build(controls=controls)
        try:
            status, body = built.request("POST", "/api/voice/start", hdrs=built.headers())
            assert status == 200
            assert json.loads(body)["result"] == {"state": "listening"}
            built.request("POST", "/api/voice/stop", hdrs=built.headers())
            assert calls == ["start", "stop"]
        finally:
            built.server.shutdown(2.0)

    def test_mute_passes_the_boolean_through(self) -> None:
        seen: list[bool] = []
        built = build(controls=s.Controls(set_mute=lambda muted: (seen.append(muted), {})[1]))
        try:
            status, _ = built.request(
                "POST", "/api/mic/mute", body=b'{"muted": true}', hdrs=built.headers()
            )
            assert status == 200
            built.request("POST", "/api/mic/mute", body=b'{"muted": false}', hdrs=built.headers())
            assert seen == [True, False]
        finally:
            built.server.shutdown(2.0)

    @pytest.mark.parametrize(
        "body", [b"", b"not json", b"{}", b'{"muted": "yes"}', b'{"muted": 1}', b"[]"]
    )
    def test_a_bad_mute_body_is_a_400_and_never_reaches_the_callable(self, body: bytes) -> None:
        seen: list[bool] = []
        built = build(controls=s.Controls(set_mute=lambda muted: (seen.append(muted), {})[1]))
        try:
            status, response = built.request(
                "POST", "/api/mic/mute", body=body, hdrs=built.headers()
            )
            assert status == 400
            assert s.BAD_REQUEST_CODE.encode() in response
            assert seen == []
        finally:
            built.server.shutdown(2.0)

    def test_an_oversized_body_is_refused_without_being_read_into_memory(self) -> None:
        built = build(max_body_bytes=64)
        try:
            status, body = built.request(
                "POST", "/api/mic/mute", body=b"x" * 5000, hdrs=built.headers()
            )
            assert status == 413
            assert s.BODY_TOO_LARGE_CODE.encode() in body
        finally:
            built.server.shutdown(2.0)

    def test_a_control_that_raises_is_a_500_and_a_recorded_degradation(self) -> None:
        def boom() -> dict[str, Any]:
            raise RuntimeError(f"the daemon said {MARKER_SPEECH}")

        built = build(controls=s.Controls(start_voice=boom))
        try:
            status, body = built.request("POST", "/api/voice/start", hdrs=built.headers())
            assert status == 500
            assert MARKER_SPEECH.encode() not in body
            recorded = built.server.status()["degradations"]
            assert [entry["code"] for entry in recorded] == [s.CONTROL_FAILED_CODE]
            assert MARKER_SPEECH not in json.dumps(recorded)
            # still serving afterwards
            assert built.request("GET", "/api/status", hdrs=built.headers())[0] in (200, 503)
        finally:
            built.server.shutdown(2.0)

    def test_status_returns_the_daemon_snapshot_and_the_server_facts(self) -> None:
        built = build(controls=s.Controls(status=lambda: {"recall": "lexical"}))
        try:
            code, body = built.request("GET", "/api/status", hdrs=built.headers())
            payload = json.loads(body)
            assert code == 200
            assert payload["daemon"] == {"recall": "lexical"}
            assert payload["http"]["dashboard"] in ("present", "absent")
        finally:
            built.server.shutdown(2.0)

    def test_a_get_on_a_control_route_is_405(self, harness: Harness) -> None:
        status, _ = harness.request("GET", "/api/voice/start", hdrs=harness.headers())
        assert status == 405

    def test_an_unknown_api_route_is_404_not_static(self, harness: Harness) -> None:
        status, _ = harness.request("POST", "/api/nope", hdrs=harness.headers())
        assert status == 404


# ── the stream ───────────────────────────────────────────────────────────────


class TestTheStream:
    def test_an_authorised_stream_receives_published_events(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            assert response.status == 200
            assert response.getheader("Content-Type") == "text/event-stream"
            assert response.getheader("Cache-Control") == "no-store"
            bus.publish("mic", {"hot": True, "ear": "host"})
            captured = read_until(response, '"mic"', seconds=3.0)
            conn.close()
            assert '"kind":"mic"' in captured.replace(" ", "")
            assert captured.startswith(":") or "data:" in captured
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_the_stream_carries_the_transcript_which_is_why_it_is_guarded(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            bus.publish("transcript", {"role": "user", "text": MARKER_SPEECH})
            captured = read_until(response, MARKER_SPEECH, seconds=3.0)
            conn.close()
            assert MARKER_SPEECH in captured
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_an_idle_stream_emits_a_keepalive_comment(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            captured = read_stream(response, seconds=1.0)
            conn.close()
            assert ":" in captured
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_a_stream_without_a_bus_is_503_and_recorded(self) -> None:
        built = build(bus=None)
        try:
            status, body = built.request("GET", "/api/events", hdrs=built.headers())
            assert status == 503
            assert s.NO_BUS_CODE.encode() in body
            assert built.server.status()["degradation_counts"][s.NO_BUS_CODE] == 1
        finally:
            built.server.shutdown(2.0)

    def test_too_many_streams_is_refused_and_recorded(self) -> None:
        bus = Bus()
        built = build(bus=bus, max_streams=1)
        try:
            conn, response = built.open_stream()
            read_stream(response, seconds=0.3)
            status, body = built.request("GET", "/api/events", hdrs=built.headers())
            assert status == 503
            assert s.TOO_MANY_STREAMS_CODE.encode() in body
            conn.close()
            assert built.server.status()["streams_refused"] == 1
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_a_disconnected_stream_frees_its_slot(self) -> None:
        bus = Bus()
        built = build(bus=bus, max_streams=1)
        try:
            conn, response = built.open_stream()
            read_stream(response, seconds=0.3)
            # BOTH, and in this order: ``socket.makefile`` holds a reference
            # that defers the real close, so closing only the connection
            # leaves the server's socket very much open.
            response.close()
            conn.close()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and built.server.status()["streams_open"] > 0:
                bus.publish("mic", {"hot": False, "ear": "host"})
                time.sleep(0.05)
            assert built.server.status()["streams_open"] == 0
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)
