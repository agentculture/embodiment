"""The daemon's push wiring (D5 t24; c47, h35): an arrival published through the runs lane
or the inlet becomes one push when it is not quiet. A fake sender stands in for the push
service; the daemon's own state is a temporary directory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from embodiment.arrivals import store as st
from embodiment.daemon import push_relay as relay_module
from tests import test_daemon_arrival_turns as base
from tests.test_http_push_fakes import FakeSender
from tests.test_push import subscription

harness = base.harness
HOST = "gwen.example.test"


def pushing(w: base.World, tmp_path: Path) -> FakeSender:
    """Give the world's daemon a push seam with a fake sender and one subscription."""
    fake = FakeSender()
    relay = relay_module.open_push(tmp_path / "push", HOST, w.store.unseen_count, lambda c, r: None)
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
    def test_a_daemon_with_no_public_hostname_has_no_push(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        assert w.app.status()["push"] == {"enabled": False, "reason": "off"}

    def test_its_push_controls_are_unbound(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        assert w.app.controls().push_key is None

    def test_the_status_counts_when_it_is_on(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        pushing(w, tmp_path)
        w.app.controls().event_inlet(event("urgent"))
        assert w.app._push.drain()
        assert w.app.status()["push"]["sent"] == 1
