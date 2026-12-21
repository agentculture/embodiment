"""The HTTP surface, driven over a real socket (task ``t16``).

Everything here binds a real ``ThreadingHTTPServer`` on 127.0.0.1 and speaks
to it with ``http.client``, because the three refusals the acceptance criterion
names are properties of the *served* request, not of a function call: a
rebinding ``Host`` only means anything once something has parsed a request line.

Three criteria, and where each is proved:

1. the foreign ``Origin`` / rebinding ``Host`` / public-host-without-an-Access-
   assertion trio, refused on a control POST **and** on the SSE stream —
   :class:`TestTheThreeRefusalsOnTheControlApi`,
   :class:`TestTheThreeRefusalsOnTheStream`;
2. a routable bind without ``--bind-public`` is a ``CliError`` with a hint —
   :class:`TestResolveBind`;
3. no served asset and no captured stream carries the gateway key or the
   install secret, and a missing ``web/dist`` is a recorded no-dashboard state
   rather than a 500 — :class:`TestNoSecretIsEverServed`,
   :class:`TestAMissingDashboard`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodiment.bus import Bus
from embodiment.cli._errors import CliError
from embodiment.http import guard as g
from embodiment.http import server as s
from tests import _http_server_support as _support
from tests._http_server_support import (
    MARKER_GATEWAY_KEY,
    MARKER_SECRET,
    MARKER_SPEECH,
    Harness,
    build,
    free_port,
    read_until,
)

dist = _support.dist
harness = _support.harness

# ── criterion 2: the bind flag ───────────────────────────────────────────────


class TestResolveBind:
    """A routable bind without the explicit flag is a CliError with a hint."""

    @pytest.mark.parametrize("address", ["127.0.0.1", "localhost", "::1", "[::1]", "127.0.0.53"])
    def test_a_loopback_bind_needs_no_flag(self, address: str) -> None:
        assert s.resolve_bind(address, bind_public=False) == address

    @pytest.mark.parametrize(
        "address", ["0.0.0.0", "::", "192.168.1.10", "10.0.0.4", "gwen.example.org", ""]
    )
    def test_a_routable_bind_without_the_flag_is_a_cli_error(self, address: str) -> None:
        with pytest.raises(CliError) as caught:
            s.resolve_bind(address, bind_public=False)
        assert caught.value.code == 1
        assert "--bind-public" in caught.value.remediation

    def test_the_error_message_names_the_address_and_the_risk(self) -> None:
        with pytest.raises(CliError) as caught:
            s.resolve_bind("0.0.0.0", bind_public=False)
        assert "0.0.0.0" in caught.value.message

    @pytest.mark.parametrize("address", ["0.0.0.0", "192.168.1.10"])
    def test_the_flag_allows_it(self, address: str) -> None:
        assert s.resolve_bind(address, bind_public=True) == address

    def test_a_hostile_address_is_refused_rather_than_resolved(self) -> None:
        with pytest.raises(CliError):
            s.resolve_bind("127.0.0.1\nX: 1", bind_public=False)

    def test_the_server_refuses_a_routable_bind_at_construction(self) -> None:
        config = s.ServerConfig(bind="0.0.0.0", port=free_port())
        guard = g.Guard(g.GuardConfig(install_secret=MARKER_SECRET))
        with pytest.raises(CliError):
            s.DashboardServer(config=config, guard=guard)


# ── criterion 1: the three refusals, on the control API ──────────────────────


class TestTheThreeRefusalsOnTheControlApi:
    def test_a_foreign_origin_post_is_refused(self, harness: Harness) -> None:
        status, body = harness.request(
            "POST", "/api/voice/start", hdrs=harness.headers(Origin="https://evil.example")
        )
        assert status == 403
        assert g.REFUSED_ORIGIN_CODE.encode() in body

    def test_a_rebinding_host_post_is_refused(self, harness: Harness) -> None:
        status, body = harness.request(
            "POST",
            "/api/voice/start",
            hdrs=harness.headers(Host="attacker.example", Origin=None),
        )
        assert status == 403
        assert g.REFUSED_HOST_CODE.encode() in body

    def test_the_public_host_without_an_assertion_is_refused(self) -> None:
        built = build(public_hostname="gwen.example.org")
        try:
            status, body = built.request(
                "POST",
                "/api/voice/start",
                hdrs=built.headers(Host="gwen.example.org", Origin=None),
            )
            assert status == 401
            assert g.REFUSED_ACCESS_MISSING_CODE.encode() in body
        finally:
            built.server.shutdown(2.0)

    def test_a_refusal_never_echoes_the_offending_header(self, harness: Harness) -> None:
        _, body = harness.request(
            "POST", "/api/voice/start", hdrs=harness.headers(Origin="https://evil.example")
        )
        assert b"evil.example" not in body

    def test_a_refused_request_never_reaches_the_control_callable(self) -> None:
        calls: list[str] = []
        built = build(controls=s.Controls(start_voice=lambda: calls.append("start") or {}))
        try:
            built.request(
                "POST", "/api/voice/start", hdrs=built.headers(Origin="https://evil.example")
            )
            assert calls == []
        finally:
            built.server.shutdown(2.0)

    def test_refusals_are_counted_in_status(self, harness: Harness) -> None:
        harness.request(
            "POST", "/api/voice/start", hdrs=harness.headers(Origin="https://evil.example")
        )
        status = harness.server.status()
        assert status["requests_refused"] == 1
        assert status["refusals_by_code"][g.REFUSED_ORIGIN_CODE] == 1


class TestTheThreeRefusalsOnTheStream:
    """The stream carries the transcript, so it is guarded exactly as a POST is."""

    def test_a_foreign_origin_stream_is_refused(self, harness: Harness) -> None:
        status, body = harness.request(
            "GET", "/api/events", hdrs=harness.headers(Origin="https://evil.example")
        )
        assert status == 403
        assert g.REFUSED_ORIGIN_CODE.encode() in body

    def test_a_rebinding_host_stream_is_refused(self, harness: Harness) -> None:
        status, body = harness.request(
            "GET", "/api/events", hdrs=harness.headers(Host="attacker.example", Origin=None)
        )
        assert status == 403
        assert g.REFUSED_HOST_CODE.encode() in body

    def test_the_public_host_stream_without_an_assertion_is_refused(self) -> None:
        built = build(public_hostname="gwen.example.org")
        try:
            status, body = built.request(
                "GET", "/api/events", hdrs=built.headers(Host="gwen.example.org", Origin=None)
            )
            assert status == 401
            assert g.REFUSED_ACCESS_MISSING_CODE.encode() in body
        finally:
            built.server.shutdown(2.0)

    def test_an_unauthenticated_stream_is_refused(self, harness: Harness) -> None:
        status, _ = harness.request("GET", "/api/events", hdrs=harness.headers(Authorization=None))
        assert status == 401

    def test_a_refused_stream_never_subscribes_to_the_bus(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            built.request("GET", "/api/events", hdrs=built.headers(Origin="https://evil.example"))
            assert built.server.status()["streams_started"] == 0
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)


# ── criterion 3a: no secret is ever served ───────────────────────────────────


class TestNoSecretIsEverServed:
    def test_no_served_asset_carries_a_secret(self, harness: Harness, dist: Path) -> None:
        served = []
        for path in ("/", "/index.html", "/assets/app.js", "/assets/app.css"):
            status, body = harness.request("GET", path, hdrs=harness.headers())
            assert status == 200, path
            served.append(body)
        blob = b"".join(served)
        assert MARKER_GATEWAY_KEY.encode() not in blob
        assert MARKER_SECRET.encode() not in blob

    def test_no_api_response_carries_a_secret(self, harness: Harness) -> None:
        bodies = [
            harness.request("GET", "/api/status", hdrs=harness.headers())[1],
            harness.request("POST", "/api/voice/start", hdrs=harness.headers())[1],
            harness.request("GET", "/api/status", hdrs=harness.headers(Authorization=None))[1],
        ]
        blob = b"".join(bodies)
        assert MARKER_GATEWAY_KEY.encode() not in blob
        assert MARKER_SECRET.encode() not in blob

    def test_no_captured_stream_carries_a_secret(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            bus.publish("state", {"component": "voice", "status": "listening"})
            bus.publish("transcript", {"role": "user", "text": MARKER_SPEECH})
            captured = read_until(response, MARKER_SPEECH, seconds=3.0)
            conn.close()
            assert MARKER_SPEECH in captured, "the stream did not deliver at all"
            assert MARKER_GATEWAY_KEY not in captured
            assert MARKER_SECRET not in captured
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_an_event_that_would_carry_a_secret_is_dropped_and_recorded(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            conn, response = built.open_stream()
            bus.publish("state", {"component": MARKER_GATEWAY_KEY, "status": "leaking"})
            bus.publish("state", {"component": "voice", "status": "listening"})
            captured = read_until(response, "listening", seconds=3.0)
            conn.close()
            assert MARKER_GATEWAY_KEY not in captured
            assert "listening" in captured
            codes = built.server.status()["degradation_counts"]
            assert codes.get(s.SECRET_IN_STREAM_CODE) == 1
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_the_server_never_reads_a_gateway_key_attribute(self) -> None:
        """The key is redaction input only; nothing in the surface exposes it."""
        built = build()
        try:
            rendered = json.dumps(built.server.status())
            assert MARKER_GATEWAY_KEY not in rendered
            assert MARKER_SECRET not in rendered
        finally:
            built.server.shutdown(2.0)


# ── criterion 3b: a missing web/dist ─────────────────────────────────────────


class TestAMissingDashboard:
    def test_a_missing_dist_serves_a_minimal_page_not_a_500(self, tmp_path: Path) -> None:
        built = build(dist_dir=tmp_path / "never-built")
        try:
            status, body = built.request("GET", "/", hdrs=built.headers())
            assert status == 200
            assert b"no dashboard" in body.lower()
        finally:
            built.server.shutdown(2.0)

    def test_the_no_dashboard_state_is_recorded_once_and_counted(self, tmp_path: Path) -> None:
        built = build(dist_dir=tmp_path / "never-built")
        try:
            built.request("GET", "/", hdrs=built.headers())
            built.request("GET", "/index.html", hdrs=built.headers())
            status = built.server.status()
            assert status["dashboard"] == "absent"
            codes = [entry["code"] for entry in status["degradations"]]
            assert codes.count(s.NO_DASHBOARD_CODE) == 1
            assert status["degradation_counts"][s.NO_DASHBOARD_CODE] == 2
        finally:
            built.server.shutdown(2.0)

    def test_the_api_still_works_without_a_dashboard(self, tmp_path: Path) -> None:
        built = build(
            dist_dir=tmp_path / "never-built", controls=s.Controls(status=lambda: {"ok": True})
        )
        try:
            status, body = built.request("GET", "/api/status", hdrs=built.headers())
            assert status == 200
            assert json.loads(body)["daemon"] == {"ok": True}
        finally:
            built.server.shutdown(2.0)

    def test_a_dist_that_is_a_file_is_an_absent_dashboard(self, tmp_path: Path) -> None:
        blocker = tmp_path / "dist"
        blocker.write_text("not a directory", encoding="utf-8")
        built = build(dist_dir=blocker)
        try:
            status, body = built.request("GET", "/", hdrs=built.headers())
            assert status == 200
            assert b"no dashboard" in body.lower()
        finally:
            built.server.shutdown(2.0)

    def test_the_default_dist_dir_is_inside_the_repo(self) -> None:
        assert s.default_dist_dir().name == "dist"
        assert s.default_dist_dir().parent.name == "web"
