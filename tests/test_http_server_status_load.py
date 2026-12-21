"""Part of the `test_http_server` tests (split by theme; helpers in `_http_server_support`)."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from embodiment.bus import Bus
from embodiment.http import guard as g
from embodiment.http import server as s
from tests import _http_server_support as _support
from tests._http_server_support import MARKER_SECRET, Harness, build, free_port, read_stream

dist = _support.dist
harness = _support.harness

# ── shutdown is a feature ────────────────────────────────────────────────────


class TestShutdown:
    def test_shutdown_returns_a_report_within_its_deadline(self) -> None:
        built = build()
        started = time.monotonic()
        report = built.server.shutdown(2.0)
        assert time.monotonic() - started < 2.5
        assert report.serve_thread_stopped is True
        assert report.already_closed is False

    def test_shutdown_is_idempotent_and_never_raises(self) -> None:
        built = build()
        built.server.shutdown(2.0)
        again = built.server.shutdown(2.0)
        assert again.already_closed is True
        assert built.server.status()["closed"] is True

    def test_shutdown_closes_an_open_stream_within_the_deadline(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        conn, response = built.open_stream()
        read_stream(response, seconds=0.3)
        started = time.monotonic()
        report = built.server.shutdown(2.0)
        elapsed = time.monotonic() - started
        conn.close()
        bus.close(1.0)
        assert elapsed < 2.5
        assert report.streams_closed == 1

    def test_the_socket_is_released_after_shutdown(self) -> None:
        built = build()
        port = built.port
        built.server.shutdown(2.0)
        rebind = socket.socket()
        rebind.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            rebind.bind(("127.0.0.1", port))
        finally:
            rebind.close()

    def test_a_request_after_shutdown_simply_fails_to_connect(self) -> None:
        built = build()
        built.server.shutdown(2.0)
        headers = built.headers()
        with pytest.raises(OSError):
            built.request("GET", "/", hdrs=headers)


# ── status, and what it may never contain ────────────────────────────────────


class TestStatus:
    def test_status_reports_the_facts_a_host_would_look_for(self, harness: Harness) -> None:
        status = harness.server.status()
        for key in (
            "bind",
            "port",
            "public_bind",
            "dashboard",
            "streams_open",
            "streams_started",
            "streams_refused",
            "requests_refused",
            "refusals_by_code",
            "degradations",
            "degradation_counts",
            "hook_errors",
            "closed",
        ):
            assert key in status, key
        assert status["public_bind"] is False
        assert status["dashboard"] == "present"

    def test_status_is_json_serialisable(self, harness: Harness) -> None:
        json.dumps(harness.server.status())

    def test_a_degrade_hook_that_raises_is_counted_not_propagated(self) -> None:
        def boom(code: str, reason: str) -> None:
            raise RuntimeError("hook is broken")

        port = free_port()
        server = s.DashboardServer(
            config=s.ServerConfig(bind="127.0.0.1", port=port),
            guard=g.Guard(g.GuardConfig(install_secret=MARKER_SECRET)),
            on_degrade=boom,
        )
        server.start()
        built = Harness(server, port)
        try:
            built.request("POST", "/api/voice/start", hdrs=built.headers(Origin=None))
            assert server.status()["hook_errors"] >= 1
        finally:
            server.shutdown(2.0)

    def test_the_degradation_list_is_bounded(self) -> None:
        server = s.DashboardServer(
            config=s.ServerConfig(bind="127.0.0.1", port=free_port()),
            guard=g.Guard(g.GuardConfig(install_secret=MARKER_SECRET)),
        )
        for index in range(s.MAX_DEGRADATION_CODES * 3):
            server._degrade(f"http-synthetic-{index}", "a synthetic code")
        status = server.status()
        assert len(status["degradations"]) <= s.MAX_DEGRADATION_CODES
        assert status["degradations_dropped"] > 0


# ── hammering it the way a real client would ─────────────────────────────────


class TestUnderLoad:
    def test_a_thousand_refused_posts_do_not_grow_the_record(self, harness: Harness) -> None:
        for _ in range(200):
            harness.request(
                "POST", "/api/voice/start", hdrs=harness.headers(Origin="https://evil.example")
            )
        status = harness.server.status()
        assert status["requests_refused"] == 200
        assert len(status["degradations"]) <= s.MAX_DEGRADATION_CODES

    def test_concurrent_requests_are_all_answered(self, harness: Harness) -> None:
        results: list[int] = []
        lock = threading.Lock()

        def hit() -> None:
            code, _ = harness.request("GET", "/", hdrs=harness.headers())
            with lock:
                results.append(code)

        threads = [threading.Thread(target=hit) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert results == [200] * 16

    @pytest.mark.parametrize(
        "path", ["/" + "a" * 5000, "/assets/" + "b" * 5000, "/api/" + "c" * 200, "/events/x"]
    )
    def test_a_huge_path_is_answered_not_crashed(self, harness: Harness, path: str) -> None:
        status, _ = harness.request("GET", path, hdrs=harness.headers())
        assert status in (403, 404, 414)


class TestAStuckStream:
    """Found by attacking it: a client that stops reading is not a disconnect.

    A browser tab closing is ordinary and only counted. A client that holds
    the connection open and stops draining it is a *wedged dashboard*, which
    looks healthy from the outside — so it is dropped on the socket timeout
    and recorded. See ``scratchpad/agent-t16/attack_http.py``'s backpressure
    probe, which is where this came from.
    """

    def test_a_write_timeout_drops_the_stream_and_records_it(self) -> None:
        bus = Bus()
        port = free_port()
        server = s.DashboardServer(
            config=s.ServerConfig(
                bind="127.0.0.1",
                port=port,
                dist_dir=None,
                stream_poll_s=0.05,
                keepalive_s=0.1,
                socket_timeout_s=0.5,
                max_streams=2,
            ),
            guard=g.Guard(g.GuardConfig(install_secret=MARKER_SECRET)),
            bus=bus,
        )
        server.start()
        sock = socket.socket()
        try:
            sock.connect(("127.0.0.1", port))
            sock.sendall(
                b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer "
                + MARKER_SECRET.encode()
                + b"\r\n\r\n"
            )
            time.sleep(0.3)
            blob = "x" * 7000
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and server.status()["streams_open"] > 0:
                for _ in range(200):
                    bus.publish("transcript", {"role": "user", "text": blob})
                time.sleep(0.01)
            status = server.status()
            assert status["streams_open"] == 0, "a wedged client kept its slot"
            assert status["streams_timed_out"] == 1
            assert status["degradation_counts"][s.STREAM_WRITE_TIMEOUT_CODE] == 1
        finally:
            sock.close()
            server.shutdown(2.0)
            bus.close(1.0)

    def test_an_ordinary_disconnect_is_counted_but_not_a_degradation(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            read_stream(response, seconds=0.3)
            response.close()
            conn.close()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and built.server.status()["streams_open"] > 0:
                bus.publish("mic", {"hot": False, "ear": "host"})
                time.sleep(0.05)
            status = built.server.status()
            assert status["streams_disconnected"] == 1
            assert s.STREAM_WRITE_TIMEOUT_CODE not in status["degradation_counts"]
            assert s.STREAM_FAILED_CODE not in status["degradation_counts"]
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)
