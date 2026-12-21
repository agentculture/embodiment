"""The /api/ear relay's own refusals and pieces (d8), against fakes rather than a daemon."""

from __future__ import annotations

import json
from typing import Any

from embodiment.daemon import device_voice as dv
from embodiment.http import server as s
from embodiment.http.server import ear as ear_module
from tests._daemon_app_support import harness  # noqa: F401  # the fixture
from tests._device_voice_support import dashboard, raw_upgrade
from tests._http_server_support import MARKER_SECRET, free_port


def _auth_headers(board: Any) -> dict[str, str]:
    return {
        "Host": f"127.0.0.1:{board.port}",
        "Origin": board.origin,
        "Authorization": f"Bearer {MARKER_SECRET}",
    }


class _NowhereEndpoint:
    """An endpoint whose port nothing listens on."""

    def __init__(self) -> None:
        self.bound_port = free_port()


class TestRefusals:
    def test_an_unreachable_endpoint_is_502_and_releases_the_lease(self) -> None:
        released: list[Any] = []
        lease = dv.DeviceEarLease(_NowhereEndpoint(), "x", released.append)
        board = dashboard(s.Controls(device_ear=lambda: {"ok": True, "lease": lease}))
        try:
            assert " 502 " in raw_upgrade(board.port, _auth_headers(board))
            assert released == [lease]
            assert board.server.status()["refusals_by_code"]["http-ear-endpoint-failed"] == 1
        finally:
            board.server.shutdown(2.0)

    def test_an_opener_that_raises_is_503_and_recorded(self) -> None:
        def broken() -> dict[str, Any]:
            raise RuntimeError("no ear")

        board = dashboard(s.Controls(device_ear=broken))
        try:
            assert " 503 " in raw_upgrade(board.port, _auth_headers(board))
            status = board.server.status()
            assert status["refusals_by_code"][ear_module.EAR_UNAVAILABLE_CODE] == 1
            assert ear_module.EAR_UNAVAILABLE_CODE in status["degradation_counts"]
        finally:
            board.server.shutdown(2.0)

    def test_an_opener_answer_without_a_lease_is_503(self) -> None:
        board = dashboard(s.Controls(device_ear=lambda: {"ok": True}))
        try:
            assert " 503 " in raw_upgrade(board.port, _auth_headers(board))
        finally:
            board.server.shutdown(2.0)

    def test_a_refusal_keeps_its_own_status_and_code(self) -> None:
        board = dashboard(
            s.Controls(device_ear=lambda: {"ok": False, "code": "x-busy", "http_status": 409})
        )
        try:
            assert " 409 " in raw_upgrade(board.port, _auth_headers(board))
            assert board.server.status()["refusals_by_code"]["x-busy"] == 1
        finally:
            board.server.shutdown(2.0)


class _Side:
    def __init__(self, incoming: list[str], *, fail_send: bool = False) -> None:
        self.incoming = incoming
        self.sent: list[str] = []
        self.closed = 0
        self.fail_send = fail_send

    def __iter__(self) -> Any:
        return iter(list(self.incoming))

    def send(self, message: str) -> None:
        if self.fail_send:
            raise OSError("gone")
        self.sent.append(message)

    def close(self) -> None:
        self.closed += 1
        if self.closed > 1:
            raise OSError("already closed")


class TestTheRelayPieces:
    def test_auth_from_the_browser_is_dropped_and_the_rest_forwarded(self) -> None:
        lease = dv.DeviceEarLease(object(), "x", lambda _: None)
        browser = _Side([json.dumps({"type": "auth", "secret": ""}), '{"type": "a"}', "not json"])
        upstream = _Side(['{"type": "response.audio.delta"}'])
        relay = ear_module.EarRelay(browser, upstream, lease)
        relay.run()
        assert upstream.sent == ['{"type": "a"}', "not json"]
        assert browser.sent == ['{"type": "response.audio.delta"}']
        assert relay.auth_dropped == 1
        assert (lease.frames_in, lease.frames_out) == (2, 1)
        assert browser.closed >= 1
        assert upstream.closed >= 1

    def test_a_side_that_fails_ends_the_relay_quietly(self) -> None:
        lease = dv.DeviceEarLease(object(), "x", lambda _: None)
        relay = ear_module.EarRelay(_Side(['{"t": 1}'], fail_send=True), _Side(["x"]), lease)
        relay.run()
        relay.close()  # a second close never raises

    def test_is_auth(self) -> None:
        assert ear_module._is_auth('{"type": "auth"}') is True
        assert ear_module._is_auth('{"type": "other"}') is False
        assert ear_module._is_auth("[1]") is False
        assert ear_module._is_auth(b"\xff") is False
        assert ear_module._is_auth(None) is False


class TestTheLease:
    def test_the_secret_is_not_in_its_repr_and_close_is_once(self) -> None:
        released: list[Any] = []
        lease = dv.DeviceEarLease(_NowhereEndpoint(), "SECRET-MARKER", released.append)
        assert "SECRET-MARKER" not in repr(lease)
        assert json.loads(lease.auth_message()) == {"type": "auth", "secret": "SECRET-MARKER"}
        assert lease.port > 0
        lease.close()
        lease.close()
        assert released == [lease]
        assert lease.closed is True

    def test_a_release_that_raises_does_not_raise_out(self) -> None:
        def broken(_: Any) -> None:
            raise RuntimeError("no")

        dv.DeviceEarLease(object(), "x", broken).close()

    def test_counters_say_what_turns_it_on(self) -> None:
        counters = dv.DeviceEarCounters(False, False)
        assert counters.refuse("other") == {"ok": False, "code": "other", "http_status": 409}
        status = counters.status()
        assert status["switch_valid"] is False
        assert status["refused_by_code"] == {"other": 1}
        assert status["default"] == "off"


class TestOneLeaseUnderARace:
    def test_two_concurrent_opens_give_one_lease(
        self, harness: Any, monkeypatch: Any  # noqa: F811
    ) -> None:
        import threading
        import time

        from embodiment.daemon.app import AppConfig
        from embodiment.daemon.app.dx import device_ear
        from tests._daemon_app_support_fakes import FakeEndpoint

        class SlowEndpoint(FakeEndpoint):
            bound_port = 1

            def attach(self) -> None:
                time.sleep(0.3)  # both opens are inside the window
                super().attach()

            def status(self) -> dict[str, Any]:
                return {"attached": self.attached}

        monkeypatch.setattr(device_ear, "make_device_endpoint", lambda secret: SlowEndpoint())
        h = harness(
            config=AppConfig(poll_interval_s=0.01, device_voice=True), listen_on_start=False
        )
        h.app.start()
        control = h.app.controls().device_ear
        results: list[dict[str, Any]] = []
        threads = [threading.Thread(target=lambda: results.append(control())) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        ok = [r for r in results if r["ok"]]
        busy = [r for r in results if not r["ok"]]
        assert len(ok) == 1
        assert [r["code"] for r in busy] == [dv.DEVICE_EAR_BUSY]
        assert h.app._device_ear.reserved is False
        ok[0]["lease"].close()
        assert control()["ok"] is True  # the slot is free again
