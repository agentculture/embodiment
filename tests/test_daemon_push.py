"""The daemon's push wiring (D5 t24; c47, h35): an arrival published through the runs lane
or the inlet becomes one push when it is not quiet. A fake sender stands in for the push
service; the daemon's own state is a temporary directory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import store as st
from embodiment.daemon import app as app_module
from embodiment.daemon import push_relay as relay_module
from embodiment.push.keys import VAPID_NAME
from embodiment.push.subscriptions import SUBSCRIPTIONS_NAME
from tests import test_daemon_arrival_turns as base
from tests.test_http_push_fakes import FakeSender
from tests.test_push import subscription

harness = base.harness
HOST = "gwen.example.test"


def pushing(w: base.World, tmp_path: Path) -> FakeSender:
    """Give the world's daemon a push seam with a fake sender and one subscription."""
    fake = FakeSender()
    relay = relay_module.open_push(
        tmp_path / "push", HOST, w.store.unseen_count, lambda c, r: None, switch_on=True
    )
    assert relay is not None
    relay.service._sender = fake
    w.app._push = relay
    assert w.app.controls().push_subscribe(subscription("one"))["ok"] is True
    return fake


def event(level: str, event_id: str = "wf-1") -> dict[str, Any]:
    return {
        "id": event_id,
        "source": "culture-rules://workflow",
        "type": "workflow.finished",
        "text": "done",
        "level": level,
    }


class TestTheDaemonSends:
    def test_a_normal_event_through_the_inlet_sends_one_push(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.app.controls().event_inlet(event("normal"))
        assert w.app._push.drain()
        assert [json.loads(c[1]) for c in fake.calls] == [{"count": 1, "level": "normal"}]

    def test_a_quiet_event_sends_none(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.app.controls().event_inlet(event("quiet"))
        assert w.app._push.drain()
        assert fake.calls == []

    def test_the_count_is_the_unseen_arrivals(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.app.controls().event_inlet(event("urgent", "wf-1"))
        assert w.app._push.drain()
        w.app.controls().event_inlet(event("urgent", "wf-2"))
        assert w.app._push.drain()
        assert [json.loads(c[1])["count"] for c in fake.calls] == [1, 2]

    def test_a_duplicate_sends_none_again(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.app.controls().event_inlet(event("urgent"))
        w.app.controls().event_inlet(event("urgent"))
        assert w.app._push.drain()
        assert len(fake.calls) == 1

    def test_marking_it_seen_sends_none(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.app.controls().event_inlet(event("urgent"))
        assert w.app._push.drain()
        w.app._run_control.mark_seen(["wf-1"])
        assert w.app._push.drain()
        assert len(fake.calls) == 1

    def test_a_run_arrival_published_by_the_lane_sends_one(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.arrive(level=st.URGENT)
        w.app._publish_and_kick("arrival", {"id": "run:r1:5", "level": "urgent", "seen": False})
        assert w.app._push.drain()
        assert len(fake.calls) == 1


class TestWithoutPush:
    def test_a_daemon_with_no_setting_has_no_push(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        push = w.app.status()["push"]
        assert push["enabled"] is False
        assert push["reason"] == relay_module.OFF_SWITCH
        assert push["missing"] == [relay_module.ENV_WEB_PUSH, relay_module.ENV_PUBLIC_HOSTNAME]

    def test_its_push_controls_are_unbound(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        assert w.app.controls().push_key is None

    def test_the_status_counts_when_it_is_on(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        pushing(w, tmp_path)
        w.app.controls().event_inlet(event("urgent"))
        assert w.app._push.drain()
        assert w.app.status()["push"]["sent"] == 1


def _state_files(w: base.World) -> list[str]:
    return sorted(p.name for p in Path(w.app._state.dir).iterdir())


class TestThePushSwitch:
    """Push has its own switch (owner decision, 2026-12-15): the public hostname, which the
    live unit already sets for the page, does not arm it."""

    def test_the_hostname_alone_sends_nothing_and_stores_no_subscription(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path, released_defaults=True, public_hostname=HOST)
        assert w.app._push is None
        assert w.app.controls().push_subscribe is None
        w.app.controls().event_inlet(event("urgent"))
        assert SUBSCRIPTIONS_NAME not in _state_files(w)
        assert VAPID_NAME not in _state_files(w)

    def test_the_hostname_alone_reads_off_and_names_the_switch(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path, released_defaults=True, public_hostname=HOST)
        push = w.app.status()["push"]
        assert push["enabled"] is False
        assert push["reason"] == relay_module.OFF_SWITCH
        assert push["switch"] == relay_module.ENV_WEB_PUSH
        assert push["switch_valid"] is True
        assert push["missing"] == [relay_module.ENV_WEB_PUSH]
        assert push["turn_on_with"] == relay_module.TURN_ON_WITH

    def test_the_switch_and_the_hostname_push_as_before(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path, public_hostname=HOST, web_push=True)
        assert w.app._push is not None
        fake = FakeSender()
        w.app._push.service._sender = fake
        assert w.app.controls().push_subscribe(subscription("one"))["ok"] is True
        w.app.controls().event_inlet(event("normal"))
        assert w.app._push.drain()
        assert [json.loads(c[1]) for c in fake.calls] == [{"count": 1, "level": "normal"}]
        assert w.app.status()["push"]["enabled"] is True
        assert SUBSCRIPTIONS_NAME in _state_files(w)

    def test_the_switch_without_a_hostname_says_the_hostname_is_missing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path, web_push=True)
        assert w.app.controls().push_key is None
        push = w.app.status()["push"]
        assert push["enabled"] is False
        assert push["reason"] == relay_module.OFF_NO_HOSTNAME
        assert push["missing"] == [relay_module.ENV_PUBLIC_HOSTNAME]

    def test_an_unknown_value_is_off_and_shown_invalid(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(
            harness, tmp_path, public_hostname=HOST, web_push=False, web_push_valid=False
        )
        assert w.app.controls().push_key is None
        push = w.app.status()["push"]
        assert push["enabled"] is False
        assert push["reason"] == relay_module.OFF_SWITCH_INVALID
        assert push["switch_valid"] is False


class TestTheEnvironment:
    def test_the_switch_is_read_from_the_environment_and_unset_is_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        realtime = app_module.RealtimeConfig()
        monkeypatch.setenv(relay_module.ENV_WEB_PUSH, "on")
        assert app_module._config_from_env(realtime, None, None).web_push is True
        monkeypatch.delenv(relay_module.ENV_WEB_PUSH)
        assert app_module._config_from_env(realtime, None, None).web_push is False
        assert app_module.AppConfig().web_push is False

    def test_an_unknown_word_is_off_and_invalid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(relay_module.ENV_WEB_PUSH, "sure")
        config = app_module._config_from_env(app_module.RealtimeConfig(), None, None)
        assert config.web_push is False
        assert config.web_push_valid is False


class TestTheCloseStopsThePushWorker:
    """Review finding 9: the push worker is stopped in the daemon's ordered shutdown, as the
    arrival voice worker is, and the stop is bounded."""

    def test_close_ends_the_worker(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        fake = pushing(w, tmp_path)
        w.app.controls().event_inlet(event("urgent"))
        assert w.app._push.drain()
        worker = w.app._push._thread
        assert worker is not None
        w.app.close(deadline=2.0)
        assert not worker.is_alive()
        assert len(fake.calls) == 1

    def test_no_worker_starts_again_after_the_stop(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        pushing(w, tmp_path)
        push = w.app._push
        assert push.stop(1.0) is True
        push.on_publish("arrival", {"id": "x", "level": "urgent", "seen": False})
        assert push._thread is None
        assert push.status()["dropped_closed"] == 1

    def test_a_send_that_hangs_does_not_hang_the_stop(self, tmp_path: Path) -> None:
        import threading
        import time

        release = threading.Event()
        relay = relay_module.open_push(
            tmp_path, HOST, lambda: 1, lambda c, r: None, switch_on=True
        )
        assert relay is not None
        relay.send = lambda _level: release.wait(10.0)  # a push service that never answers
        relay.on_publish("arrival", {"id": "x", "level": "urgent", "seen": False})
        started = time.monotonic()
        assert relay.stop(0.2) is False
        assert time.monotonic() - started < 2.0
        release.set()
