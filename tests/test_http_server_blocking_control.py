"""Part of the `test_http_server` tests (split by theme; helpers in `_http_server_support`)."""

from __future__ import annotations

import http.client
import json
import threading
import time
from typing import Any

from embodiment.http import server as s
from tests import _http_server_support as _support
from tests._http_server_support import Harness, build

dist = _support.dist
harness = _support.harness


class TestAControlThatBlocks:
    """Round 3 review: ``Controls`` documents "may not block" and nothing
    enforced it.

    A blocking callable pinned its ``ThreadingHTTPServer`` thread for as long
    as it liked, and the client waited with it. The contract is enforced now:
    the call runs on a bounded pool, the request waits at most
    ``control_timeout_s``, and the answer is a recorded 503. The callable is
    not killed — Python cannot — it is *abandoned*, which is why the pool is
    bounded and why exhausting it is its own recorded refusal.
    """

    def test_a_blocking_control_is_a_503_within_the_bound(self) -> None:
        release = threading.Event()

        def sleeper() -> dict[str, Any]:
            release.wait(60)
            return {}

        built = build(controls=s.Controls(start_voice=sleeper), control_timeout_s=0.5)
        try:
            started = time.monotonic()
            status, body = built.request("POST", "/api/voice/start", hdrs=built.headers())
            elapsed = time.monotonic() - started
            assert status == 503
            assert s.CONTROL_TIMEOUT_CODE.encode() in body
            assert elapsed < 3.0, f"the client waited {elapsed:.1f}s"
            counts = built.server.status()["degradation_counts"]
            assert counts[s.CONTROL_TIMEOUT_CODE] == 1
            assert built.server.status()["controls_timed_out"] == 1
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_the_server_still_answers_after_a_control_wedges(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(
                start_voice=lambda: (release.wait(60), {})[1],
                status=lambda: {"alive": True},
            ),
            control_timeout_s=0.5,
        )
        try:
            built.request("POST", "/api/voice/start", hdrs=built.headers())
            code, body = built.request("GET", "/api/status", hdrs=built.headers())
            assert code == 200
            assert json.loads(body)["daemon"] == {"alive": True}
            assert built.request("GET", "/", hdrs=built.headers())[0] == 200
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_status_is_bounded_by_the_same_deadline(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(status=lambda: (release.wait(60), {})[1]), control_timeout_s=0.5
        )
        try:
            started = time.monotonic()
            code, body = built.request("GET", "/api/status", hdrs=built.headers())
            assert code == 503
            assert s.CONTROL_TIMEOUT_CODE.encode() in body
            assert time.monotonic() - started < 3.0
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_exhausting_the_pool_is_its_own_recorded_refusal(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(start_voice=lambda: (release.wait(60), {})[1]),
            control_timeout_s=0.3,
            control_workers=1,
        )
        try:
            for _ in range(s.MAX_CONTROL_INFLIGHT + 2):
                status, body = built.request("POST", "/api/voice/start", hdrs=built.headers())
                assert status == 503
            counts = built.server.status()["degradation_counts"]
            assert counts.get(s.CONTROL_BUSY_CODE, 0) >= 1
            assert built.server.status()["controls_inflight"] >= 1
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_an_abandoned_control_releases_its_slot_when_it_finishes(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(start_voice=lambda: (release.wait(60), {})[1]),
            control_timeout_s=0.3,
        )
        try:
            built.request("POST", "/api/voice/start", hdrs=built.headers())
            assert built.server.status()["controls_inflight"] == 1
            release.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and built.server.status()["controls_inflight"]:
                time.sleep(0.05)
            assert built.server.status()["controls_inflight"] == 0
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_a_prompt_control_is_not_slowed_down(self) -> None:
        built = build(controls=s.Controls(start_voice=lambda: {"state": "listening"}))
        try:
            started = time.monotonic()
            status, body = built.request("POST", "/api/voice/start", hdrs=built.headers())
            assert status == 200
            assert json.loads(body)["result"] == {"state": "listening"}
            assert time.monotonic() - started < 1.0
        finally:
            built.server.shutdown(2.0)

    def test_shutdown_reports_a_control_it_left_running(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(start_voice=lambda: (release.wait(60), {})[1]),
            control_timeout_s=0.3,
        )
        built.request("POST", "/api/voice/start", hdrs=built.headers())
        started = time.monotonic()
        report = built.server.shutdown(2.0)
        elapsed = time.monotonic() - started
        release.set()
        assert elapsed < 2.5, "shutdown waited for an abandoned control"
        assert report.controls_unfinished == 1


# ── review finding 8: a refusal with an unread body must not poison keep-alive ─


class TestARefusedPostWithAnUnreadBody:
    """``protocol_version`` is HTTP/1.1, so the connection stays open after an
    answer. A refusal issued BEFORE the body is read (the guard's 401/403, a
    route's 405) used to leave the body sitting in the socket, where it was
    parsed as the NEXT request line — reproduced live by the reviewer: a
    refused POST followed by a valid GET on the same connection got the GET
    answered with a 400 for a request it never sent. Now every such refusal
    closes the connection and says so (``Connection: close``), so a keep-alive
    client reconnects and the follow-up is answered on a clean socket.
    """

    @staticmethod
    def _refused_then_get(
        built: Harness, refused_headers: dict[str, str], path: str = "/api/voice/start"
    ) -> tuple[http.client.HTTPResponse, int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", built.port, timeout=5)
        try:
            conn.request("POST", path, body=b'{"muted": true}' * 8, headers=refused_headers)
            first = conn.getresponse()
            first.read()
            # The same HTTPConnection object: it reuses the socket unless the
            # server said ``Connection: close``, in which case it reopens.
            conn.request("GET", "/index.html", headers=built.headers())
            second = conn.getresponse()
            return first, second.status, second.read()
        finally:
            conn.close()

    def test_a_guard_refusal_then_a_valid_get_on_the_same_connection(
        self, harness: Harness
    ) -> None:
        first, status, body = self._refused_then_get(
            harness, harness.headers(Origin="https://evil.example")
        )
        assert first.status == 403
        assert first.getheader("Connection", "").lower() == "close"
        assert status == 200, body
        assert b"<title>gwen</title>" in body

    def test_a_route_refusal_then_a_valid_get_on_the_same_connection(
        self, harness: Harness
    ) -> None:
        first, status, body = self._refused_then_get(harness, harness.headers(), path="/api/status")
        assert first.status == 405
        assert first.getheader("Connection", "").lower() == "close"
        assert status == 200, body

    def test_an_unknown_api_route_then_a_valid_get(self, harness: Harness) -> None:
        first, status, body = self._refused_then_get(
            harness, harness.headers(), path="/api/no-such-thing"
        )
        assert first.status == 404
        assert status == 200, body

    def test_a_refusal_never_consumes_the_body_as_a_request(self, harness: Harness) -> None:
        """The body's bytes must not be counted as a request of their own."""
        self._refused_then_get(harness, harness.headers(Origin="https://evil.example"))
        status = harness.server.status()
        assert status["requests_refused"] == 1
        assert status["requests_served"] == 1
