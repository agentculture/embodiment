"""Device voice (owner decision d8): the page's own device as Gwen's ear, through /api/ear.

Off by default and nothing changes; on, the route passes the same guard as every other
route, relays both ways to a real loopback ``RemoteEndpoint``, holds one connection, and
detaches the ear when the browser goes.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
from typing import Any

import pytest

from embodiment.daemon import device_voice as dv
from embodiment.daemon.app import AppConfig
from embodiment.http import guard as g
from tests._daemon_app_support import harness  # noqa: F401  # the fixture
from tests._daemon_app_support_fakes import FakeEndpoint
from tests._device_voice_support import (
    PUBLIC_HOST,
    append_frame,
    dashboard,
    raw_upgrade,
    recv_type,
    wait_for,
)
from tests._http_server_support import MARKER_SECRET

ON = dataclasses.replace(AppConfig(poll_interval_s=0.01), device_voice=True)


@pytest.fixture
def lane_on(harness: Any) -> Any:  # noqa: F811  # the fixture, by name
    h = harness(config=ON, listen_on_start=False)
    h.app.start()
    board = dashboard(h.app.controls())
    yield h, board
    board.server.shutdown(2.0)


class TestTheSwitch:
    @pytest.mark.parametrize("word", ["on", "1", "true", "yes", " ON "])
    def test_on_words(self, word: str) -> None:
        assert dv.device_voice_switch(word) is True
        assert dv.device_voice_switch_valid(word) is True

    @pytest.mark.parametrize("word", [None, "", "off", "0", "false", "no"])
    def test_off_words_are_valid_and_off(self, word: Any) -> None:
        assert dv.device_voice_switch(word) is False
        assert dv.device_voice_switch_valid(word) is True

    def test_an_unknown_word_is_off_and_invalid(self) -> None:
        assert dv.device_voice_switch("maybe") is False
        assert dv.device_voice_switch_valid("maybe") is False


class TestOffChangesNothing:
    def test_the_default_is_off_and_binds_no_route(self, harness: Any) -> None:  # noqa: F811
        assert AppConfig().device_voice is False
        h = harness(listen_on_start=False)
        h.app.start()
        assert h.app.controls().device_ear is None
        status = h.app.status()
        assert status["realtime_ear_enabled"] is False
        assert status["realtime_ws_url"] is None
        entry = status["device_voice"]
        assert entry["enabled"] is False
        assert entry["route"] is None
        assert entry["switch"] == "EMBODIMENT_DEVICE_VOICE"
        assert entry["turn_on_with"] == "EMBODIMENT_DEVICE_VOICE=on"

    def test_the_route_is_the_unknown_route_404(self, harness: Any) -> None:  # noqa: F811
        h = harness(listen_on_start=False)
        h.app.start()
        board = dashboard(h.app.controls())
        try:
            line = raw_upgrade(
                board.port,
                {"Host": f"127.0.0.1:{board.port}", "Authorization": "Bearer MARKER"},
            )
            assert " 401 " in line  # the guard first, as for every /api/ path
            line = raw_upgrade(
                board.port,
                {"Host": f"127.0.0.1:{board.port}", "Authorization": f"Bearer {MARKER_SECRET}"},
            )
            assert " 404 " in line
            assert h.app.status()["ear"]["active"] is None
        finally:
            board.server.shutdown(2.0)


class TestTheGuard:
    def test_no_secret_is_refused_and_counted(self, lane_on: Any) -> None:
        h, board = lane_on
        line = raw_upgrade(board.port, {"Host": f"127.0.0.1:{board.port}", "Origin": board.origin})
        assert " 401 " in line
        assert board.server.status()["requests_refused"] == 1
        assert h.app.status()["ear"]["active"] is None

    def test_a_foreign_origin_is_refused(self, lane_on: Any) -> None:
        h, board = lane_on
        line = raw_upgrade(
            board.port,
            {
                "Host": f"127.0.0.1:{board.port}",
                "Origin": "https://elsewhere.invalid",
                "Authorization": f"Bearer {MARKER_SECRET}",
            },
        )
        assert " 403 " in line
        assert h.app.status()["ear"]["active"] is None

    def test_access_admits_without_the_install_secret(self, harness: Any) -> None:  # noqa: F811
        h = harness(config=ON, listen_on_start=False)
        h.app.start()
        board = dashboard(h.app.controls(), verifier=lambda tok: g.AssertionResult(valid=True))
        try:
            base = {"Host": PUBLIC_HOST, "Origin": f"https://{PUBLIC_HOST}"}
            assert " 401 " in raw_upgrade(board.port, base)
            assert h.app.status()["ear"]["active"] is None
            line = raw_upgrade(board.port, {**base, "Cf-Access-Jwt-Assertion": "a.b.c"})
            assert " 101 " in line
            # The raw socket closed: the relay ends and the ear is let go.
            assert wait_for(lambda: h.app.status()["ear"]["active"] is None)
            assert h.app.status()["device_voice"]["opened"] == 1
        finally:
            board.server.shutdown(2.0)


class TestTheRelay:
    def test_frames_go_both_ways_and_close_detaches(self, lane_on: Any) -> None:
        h, board = lane_on
        assert h.app.status()["realtime_ws_url"] == "/api/ear"
        with board.connect() as ws:
            assert recv_type(ws, "session.created") is not None
            assert h.app.status()["ear"]["active"] == "device"
            ws.send(json.dumps({"type": "auth", "secret": ""}))  # dropped, never forwarded
            before = h.app.status()["audio"]["frames_captured"]
            for _ in range(3):
                ws.send(append_frame(b"\x01\x00" * 960))
            assert wait_for(lambda: h.app.status()["audio"]["frames_captured"] >= before + 3)
            h.app._ear_endpoint.play(b"\x02\x00" * 2400)
            assert recv_type(ws, "response.audio.delta") is not None
            # Counted once the send returned, which can be just after the frame arrived.
            assert wait_for(lambda: h.app.status()["device_voice"]["frames_out"] >= 1)
            assert wait_for(lambda: h.app.status()["device_voice"]["frames_in"] == 3)
            entry = h.app.status()["device_voice"]
            assert entry["connected"] is True
            assert entry["frames_in"] == 3
            assert h.app._ear_endpoint.status()["unknown_frames"] == 0
        assert wait_for(lambda: h.app.status()["ear"]["active"] is None)
        entry = h.app.status()["device_voice"]
        assert entry["connected"] is False
        assert entry["released"] == 1

    def test_one_connection_at_a_time(self, lane_on: Any) -> None:
        h, board = lane_on
        with board.connect() as ws:
            assert recv_type(ws, "session.created") is not None
            line = raw_upgrade(
                board.port,
                {
                    "Host": f"127.0.0.1:{board.port}",
                    "Origin": board.origin,
                    "Authorization": f"Bearer {MARKER_SECRET}",
                },
            )
            assert " 409 " in line
            refused = board.server.status()["refusals_by_code"]
            assert refused[dv.DEVICE_EAR_BUSY] == 1
            assert h.app.status()["device_voice"]["refused_by_code"] == {dv.DEVICE_EAR_BUSY: 1}
            assert h.app.status()["ear"]["active"] == "device"

    def test_a_plain_get_and_a_post_are_refused(self, lane_on: Any) -> None:
        h, board = lane_on
        headers = {"Authorization": f"Bearer {MARKER_SECRET}", "Origin": board.origin}
        for method, expected in (("GET", 400), ("POST", 405)):
            conn = http.client.HTTPConnection("127.0.0.1", board.port, timeout=5)
            conn.request(method, "/api/ear", headers=headers)
            assert conn.getresponse().status == expected
            conn.close()
        refused = board.server.status()["refusals_by_code"]
        assert refused["http-ear-not-upgrade"] == 1
        assert h.app.status()["ear"]["active"] is None

    def test_the_server_closing_ends_the_relay(self, lane_on: Any) -> None:
        h, board = lane_on
        with board.connect() as ws:
            assert recv_type(ws, "session.created") is not None
            board.server.shutdown(2.0)
            assert wait_for(lambda: h.app.status()["ear"]["active"] is None)


class TestTheHandover:
    def test_the_device_pre_empts_the_room_and_leaves_no_ear(self, lane_on: Any) -> None:
        h, board = lane_on
        h.app.controls().start_voice()
        assert h.app.status()["ear"]["active"] == "host"
        with board.connect() as ws:
            assert recv_type(ws, "session.created") is not None
            assert h.app.status()["ear"]["active"] == "device"
        assert wait_for(lambda: h.app.status()["ear"]["active"] is None)

    def test_refused_by_policy_when_pre_empt_is_off(self, harness: Any) -> None:  # noqa: F811
        h = harness(config=dataclasses.replace(ON, preempt_ear=False), listen_on_start=True)
        h.app.start()
        board = dashboard(h.app.controls())
        try:
            line = raw_upgrade(
                board.port,
                {
                    "Host": f"127.0.0.1:{board.port}",
                    "Origin": board.origin,
                    "Authorization": f"Bearer {MARKER_SECRET}",
                },
            )
            assert " 409 " in line
            assert h.app.status()["ear"]["active"] == "host"
            assert board.server.status()["refusals_by_code"][dv.DEVICE_EAR_REFUSED] == 1
        finally:
            board.server.shutdown(2.0)

    def test_a_later_handover_is_not_undone_by_the_device_leaving(self, lane_on: Any) -> None:
        h, board = lane_on
        with board.connect() as ws:
            assert recv_type(ws, "session.created") is not None
            room = FakeEndpoint(name="host")
            assert h.app.attach_ear("host", room).attached
        assert wait_for(lambda: h.app.status()["device_voice"]["released"] == 1)
        assert h.app.status()["ear"]["active"] == "host"


class TestTheOpenerFailsClosed:
    def test_an_endpoint_that_cannot_be_built(
        self, harness: Any, monkeypatch: Any  # noqa: F811
    ) -> None:
        from embodiment.daemon.app.dx import device_ear

        def broken(secret: str) -> Any:
            del secret  # the endpoint is never built
            raise RuntimeError("no endpoint")

        monkeypatch.setattr(device_ear, "make_device_endpoint", broken)
        h = harness(config=ON, listen_on_start=False)
        h.app.start()
        outcome = h.app.controls().device_ear()
        assert outcome == {"ok": False, "code": dv.DEVICE_EAR_UNAVAILABLE, "http_status": 503}

    def test_an_endpoint_that_attaches_but_does_not_listen(
        self, harness: Any, monkeypatch: Any  # noqa: F811
    ) -> None:
        from embodiment.daemon.app.dx import device_ear

        quiet = FakeEndpoint(name="device")
        quiet.status = lambda: {"attached": False}  # type: ignore[attr-defined]
        monkeypatch.setattr(device_ear, "make_device_endpoint", lambda secret: quiet)
        h = harness(config=ON, listen_on_start=False)
        h.app.start()
        outcome = h.app.controls().device_ear()
        assert outcome["code"] == dv.DEVICE_EAR_UNAVAILABLE
        assert h.app.status()["ear"]["active"] is None


class TestTheEnvironment:
    def test_on_unset_and_an_unknown_word(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from embodiment.daemon import app as app_module

        realtime = app_module.RealtimeConfig()
        monkeypatch.setenv(dv.ENV_DEVICE_VOICE, "on")
        assert app_module._config_from_env(realtime, None, None).device_voice is True
        monkeypatch.setenv(dv.ENV_DEVICE_VOICE, "sure")
        config = app_module._config_from_env(realtime, None, None)
        assert config.device_voice is False
        assert config.device_voice_valid is False
        monkeypatch.delenv(dv.ENV_DEVICE_VOICE)
        config = app_module._config_from_env(realtime, None, None)
        assert config.device_voice is False
        assert config.device_voice_valid is True
