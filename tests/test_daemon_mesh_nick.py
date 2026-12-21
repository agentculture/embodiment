"""Daemon wiring D (t15), mesh nick retry and the ``main()`` wiring."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.app import entry as app_entry
from embodiment.mesh_client import MeshConfig
from tests import _daemon_mesh_support as _support
from tests._daemon_mesh_support import _lane, _StubClient, _wired, wait_for

harness = _support.harness


class TestNickRetry:
    def test_a_433_at_reconnect_is_retried_once_after_a_bounded_wait(
        self, harness: Any, tmp_path: Path
    ) -> None:
        clients: list[_StubClient] = []

        def factory(cfg: MeshConfig, cb: Any) -> _StubClient:
            client = _StubClient("registered", registrations=1)
            clients.append(client)
            return client

        lane = _lane(tmp_path, MeshConfig(), factory=factory, nick_retry_wait_s=0.2)
        h = _wired(harness, lane)
        h.app.start()
        wait_for(lambda: h.app.status()["mesh"]["state"] == "registered")
        clients[0].state = "nick-taken"  # her own ghost holds the nick after a drop
        time.sleep(0.1)
        assert len(clients) == 1
        assert app_module.APP_MESH_NICK_TAKEN not in h.ledger_codes()
        wait_for(lambda: len(clients) == 2)
        assert clients[0].closed == 1
        assert clients[1].started == 1
        assert h.app.status()["mesh"]["nick_retries"] == 1
        assert app_module.APP_MESH_NICK_TAKEN not in h.ledger_codes()

    def test_a_retry_that_got_her_back_is_available_again_on_a_later_drop(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Review of #117, finding 7: the one retry was once per daemon LIFETIME, so a
        second blip (day 2) left her off the mesh until a restart."""
        clients: list[_StubClient] = []

        def factory(cfg: MeshConfig, cb: Any) -> _StubClient:
            client = _StubClient("registered", registrations=1)
            clients.append(client)
            return client

        lane = _lane(tmp_path, MeshConfig(), factory=factory, nick_retry_wait_s=0.05)
        h = _wired(harness, lane)
        h.app.start()
        wait_for(lambda: h.app.status()["mesh"]["state"] == "registered")
        clients[0].state = "nick-taken"
        wait_for(lambda: len(clients) == 2)
        wait_for(lambda: h.app.status()["mesh"]["state"] == "registered")
        time.sleep(0.1)  # the tick sees her up again
        clients[1].state = "nick-taken"  # the next day's blip
        wait_for(lambda: len(clients) == 3)
        assert h.app.status()["mesh"]["nick_retries"] == 2
        assert app_module.APP_MESH_NICK_TAKEN not in h.ledger_codes()

    def test_a_433_that_persists_is_recorded(self, harness: Any, tmp_path: Path) -> None:
        clients: list[_StubClient] = []

        def factory(cfg: MeshConfig, cb: Any) -> _StubClient:
            first = not clients
            client = _StubClient("registered" if first else "nick-taken", registrations=0)
            client.registrations = 1 if first else 0
            clients.append(client)
            return client

        lane = _lane(tmp_path, MeshConfig(), factory=factory, nick_retry_wait_s=0.1)
        h = _wired(harness, lane)
        h.app.start()
        wait_for(lambda: h.app.status()["mesh"]["state"] == "registered")
        clients[0].state = "nick-taken"
        wait_for(lambda: app_module.APP_MESH_NICK_TAKEN in h.ledger_codes())
        time.sleep(0.3)
        assert len(clients) == 2  # once, never a loop

    def test_a_433_at_first_start_stays_off_and_is_recorded_at_once(
        self, harness: Any, tmp_path: Path
    ) -> None:
        clients: list[_StubClient] = []

        def factory(cfg: MeshConfig, cb: Any) -> _StubClient:
            clients.append(_StubClient("nick-taken", registrations=0))
            return clients[-1]

        lane = _lane(tmp_path, MeshConfig(), factory=factory, nick_retry_wait_s=0.05)
        h = _wired(harness, lane)
        h.app.start()
        wait_for(lambda: app_module.APP_MESH_NICK_TAKEN in h.ledger_codes())
        time.sleep(0.2)
        assert len(clients) == 1


# ── main(): the lane from the env, and no client started by building ───────────


class TestMain:
    def _main(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
        built: list[Any] = []

        class Recording:
            def __init__(self, config: Any, on_message: Any = None) -> None:
                self.config = config
                self.started = False
                built.append(self)

            def start(self) -> None:
                self.started = True

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        for name in ("EMBODIMENT_MESH", "EMBODIMENT_MESH_NICK", "EMBODIMENT_MESH_SERVER"):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(app_entry, "MeshClient", Recording)
        application = app_module.main()
        return application, built

    def test_main_builds_the_mesh_lane_on_by_default_and_starts_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application, built = self._main(tmp_path, monkeypatch)
        try:
            lane = application._mesh
            assert lane is not None
            assert lane.config.enabled is True
            assert lane.config.nick == "spark-gwen"
            assert lane.judge == app_module.MESH_JUDGE_ROLE == "senses"
            assert isinstance(lane.presence, app_module.PresenceGauge)
            assert built == []  # the client is built by start(), never by main()
            assert Path(lane.book._path).parent == Path(application._state.dir)
        finally:
            application.close(deadline=2.0)

    def test_main_takes_the_agent_secret_out_of_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "agent-secret-for-the-test-0123456789"
        monkeypatch.setenv("CULTURE_AGENT_SECRET", secret)
        application, _ = self._main(tmp_path, monkeypatch)
        try:
            assert "CULTURE_AGENT_SECRET" not in os.environ  # no child can inherit it
            lane = application._mesh
            assert lane is not None
            assert lane.config.sasl_secret == secret
            assert secret not in repr(lane.config)
            assert secret not in json.dumps(application.status(), default=str)
        finally:
            application.close(deadline=2.0)

    def test_main_with_the_mesh_off_has_a_lane_that_never_builds_a_client(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application, built = self._main(tmp_path, monkeypatch, EMBODIMENT_MESH="off")
        try:
            assert application._mesh.config.enabled is False
        finally:
            application.close(deadline=2.0)
        assert built == []
