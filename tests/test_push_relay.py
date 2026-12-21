"""The push relay (D5 t24; c47, h35): the controls of the push routes, and the send on an
arrival. A fake sender stands in for the push service: no test contacts a real one."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import push_relay as relay_module
from embodiment.daemon.push_relay import ArrivalPush, push_controls
from embodiment.push.service import PushService
from tests._push_support import subscription

SUBJECT = "https://gwen.example.test"
HOST = "gwen.example.test"
LEVEL, COUNT, CODE = "level", "count", "code"


class FakeSender:
    """Records each call and answers a status per endpoint (default 201). No network."""

    def __init__(self, answers: dict[str, int] | None = None, default_status: int = 201) -> None:
        self.calls: list[tuple[dict, str, str, str]] = []
        self.answers = answers or {}
        self.default_status = default_status

    def __call__(self, info: Any, payload: str, subject: str, urgency: str) -> int:
        self.calls.append((info, payload, subject, urgency))
        return self.answers.get(info["endpoint"], self.default_status)


class Ledger:
    def __init__(self) -> None:
        self.codes: list[str] = []

    def __call__(self, code: str, reason: str) -> None:
        self.codes.append(code)


class Rig:
    def __init__(self, tmp_path: Path, unseen: int = 1, sender: Any = None) -> None:
        self.sender = sender or FakeSender()
        self.service = PushService.open(tmp_path, SUBJECT, self.sender)
        self.unseen = unseen
        self.ledger = Ledger()
        self.relay = ArrivalPush(self.service, lambda: self.unseen, self.ledger)
        self.controls = push_controls(self.service)

    def event(self, level: str, seen: bool = False) -> dict[str, Any]:
        return {"id": "a1", "level": level, "source": "run", "seen": seen, "at": 1.0}

    def publish(self, level: str, seen: bool = False, kind: str = "arrival") -> None:
        self.relay.on_publish(kind, self.event(level, seen))
        assert self.relay.drain()

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(call[1]) for call in self.sender.calls]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = Rig(tmp_path)
    made.controls["push_subscribe"](subscription("one"))
    return made


class TestTheSend:
    @pytest.mark.parametrize("level", ["normal", "urgent"])
    def test_a_loud_arrival_sends_one_push_with_its_level_and_count(
        self, rig: Rig, level: str
    ) -> None:
        rig.unseen = 3
        rig.publish(level)
        assert rig.payloads() == [{LEVEL: level, COUNT: 3}]

    def test_a_quiet_arrival_sends_none(self, rig: Rig) -> None:
        rig.publish("quiet")
        assert rig.sender.calls == []

    def test_a_quiet_arrival_is_counted(self, rig: Rig) -> None:
        rig.publish("quiet")
        assert rig.relay.status()["skipped_quiet"] == 1

    def test_marking_an_arrival_seen_sends_none(self, rig: Rig) -> None:
        rig.publish("urgent", seen=True)
        assert rig.sender.calls == []

    def test_an_event_that_is_not_an_arrival_sends_none(self, rig: Rig) -> None:
        rig.publish("urgent", kind="run")
        assert rig.sender.calls == []

    def test_an_arrival_already_seen_when_the_worker_reads_sends_none(self, rig: Rig) -> None:
        rig.unseen = 0
        rig.publish("urgent")
        assert rig.sender.calls == []

    def test_an_arrival_with_no_subscription_sends_none(self, tmp_path: Path) -> None:
        bare = Rig(tmp_path)
        bare.publish("urgent")
        assert bare.sender.calls == []

    def test_the_payload_holds_only_the_level_and_the_count(self, rig: Rig) -> None:
        event = {**rig.event("urgent"), "text": "the door code is 4", "run_id": "r1"}
        rig.relay.on_publish("arrival", event)
        assert rig.relay.drain()
        assert sorted(json.loads(rig.sender.calls[0][1])) == [COUNT, LEVEL]

    def test_the_send_is_not_on_the_thread_that_published(self, tmp_path: Path) -> None:
        seen: list[int] = []

        def sender(info: Any, payload: str, subject: str, urgency: str) -> int:
            seen.append(threading.get_ident())
            return 201

        made = Rig(tmp_path, sender=sender)
        made.controls["push_subscribe"](subscription("one"))
        made.publish("urgent")
        assert seen != [threading.get_ident()]
        assert len(seen) == 1

    def test_a_slow_send_does_not_hold_the_publisher(self, tmp_path: Path) -> None:
        gate = threading.Event()

        def sender(info: Any, payload: str, subject: str, urgency: str) -> int:
            gate.wait(5.0)
            return 201

        made = Rig(tmp_path, sender=sender)
        made.controls["push_subscribe"](subscription("one"))
        made.relay.on_publish("arrival", made.event("urgent"))
        assert made.relay.queued == 1
        gate.set()
        assert made.relay.drain()


class TestFailures:
    def test_a_failed_send_is_counted_and_recorded(self, tmp_path: Path) -> None:
        made = Rig(tmp_path, sender=FakeSender(default_status=500))
        made.controls["push_subscribe"](subscription("one"))
        made.publish("urgent")
        assert made.relay.status()["failed"] == 1
        assert made.ledger.codes == [relay_module.PUSH_SEND_FAILED_CODE]

    def test_a_sender_that_raises_never_reaches_the_publisher(self, tmp_path: Path) -> None:
        def sender(info: Any, payload: str, subject: str, urgency: str) -> int:
            raise RuntimeError("boom")

        made = Rig(tmp_path, sender=sender)
        made.controls["push_subscribe"](subscription("one"))
        made.publish("urgent")
        assert made.relay.status()["failed"] == 1

    def test_an_unseen_count_that_raises_is_a_counted_worker_failure(self, tmp_path: Path) -> None:
        made = Rig(tmp_path)
        made.controls["push_subscribe"](subscription("one"))

        def broken() -> int:
            raise OSError("disk")

        made.relay._unseen = broken
        made.publish("urgent")
        assert made.relay.status()["worker_failures"] == 1
        assert made.ledger.codes == [relay_module.PUSH_WORKER_FAILED_CODE]

    def test_a_ledger_that_raises_never_reaches_the_publisher(self, tmp_path: Path) -> None:
        def ledger(code: str, reason: str) -> None:
            raise OSError("ledger")

        made = Rig(tmp_path, sender=FakeSender(default_status=500))
        made.controls["push_subscribe"](subscription("one"))
        made.relay._record = ledger
        made.publish("urgent")
        assert made.relay.status()["failed"] == 1

    def test_a_subscription_the_service_reports_gone_is_removed(self, tmp_path: Path) -> None:
        sub = subscription("gone")
        made = Rig(tmp_path, sender=FakeSender({sub["endpoint"]: 410}))
        made.controls["push_subscribe"](sub)
        made.publish("urgent")
        assert made.relay.status()["removed"] == 1
        assert made.relay.status()["subscriptions"] == 0

    def test_a_full_queue_is_counted_and_recorded(self, tmp_path: Path) -> None:
        gate = threading.Event()

        def sender(info: Any, payload: str, subject: str, urgency: str) -> int:
            gate.wait(5.0)
            return 201

        made = Rig(tmp_path, sender=sender)
        made.relay = ArrivalPush(made.service, lambda: 1, made.ledger, bound=1)
        made.controls["push_subscribe"](subscription("one"))
        for _ in range(4):
            made.relay.on_publish("arrival", made.event("urgent"))
        gate.set()
        assert made.relay.dropped_full >= 1
        assert relay_module.PUSH_QUEUE_FULL_CODE in made.ledger.codes
        assert made.relay.drain()

    def test_a_malformed_event_never_raises(self, rig: Rig) -> None:
        for bad in (None, "x", [], {"level": ["urgent"]}):
            rig.relay.on_publish("arrival", bad)
        assert rig.sender.calls == []

    def test_stop_ends_the_worker_when_the_queue_is_full(self, tmp_path: Path) -> None:
        """Review finding 10: the stop marker did not fit a full queue, so the join always ran
        out and the close reported the worker as not stopped. It ends once what it holds is
        sent, and the stop counts no arrival as dropped."""
        gate = threading.Event()
        sent: list[str] = []

        def sender(info: Any, payload: str, subject: str, urgency: str) -> int:
            gate.wait(5.0)
            sent.append(payload)
            return 201

        made = Rig(tmp_path, sender=sender)
        made.relay = ArrivalPush(made.service, lambda: 1, made.ledger, bound=1)
        made.controls["push_subscribe"](subscription("one"))
        made.relay.on_publish("arrival", made.event("urgent"))  # the worker holds this one
        deadline = time.monotonic() + 2.0
        while made.relay._queue.qsize() and time.monotonic() < deadline:
            time.sleep(0.01)
        made.relay.on_publish("arrival", made.event("urgent"))  # this one fills the queue
        assert made.relay._queue.full()
        dropped = made.relay.dropped_full
        threading.Timer(0.2, gate.set).start()
        assert made.relay.stop(3.0) is True
        assert made.relay.dropped_full == dropped
        assert len(sent) == 2

    def test_stop_ends_the_worker(self, rig: Rig) -> None:
        rig.publish("urgent")
        rig.relay.stop()
        assert rig.relay.drain()


class TestTheControls:
    def test_the_key_is_the_public_key(self, rig: Rig) -> None:
        answer = rig.controls["push_key"]()
        assert answer == {"ok": True, "public_key": rig.service.public_key()}

    def test_a_subscription_is_stored_before_ok(self, tmp_path: Path) -> None:
        made = Rig(tmp_path)
        answer = made.controls["push_subscribe"](subscription("one"))
        assert answer["ok"] is True
        assert len(made.service.subscriptions.all()) == 1

    def test_the_answer_never_holds_the_endpoint(self, tmp_path: Path) -> None:
        made = Rig(tmp_path)
        sub = subscription("one")
        answer = made.controls["push_subscribe"](sub)
        assert sub["endpoint"] not in json.dumps(answer)

    def test_the_same_subscription_again_is_one(self, rig: Rig) -> None:
        rig.controls["push_subscribe"](subscription("one"))
        rig.controls["push_subscribe"](subscription("one"))
        assert len(rig.service.subscriptions.all()) == 1

    def test_a_bad_endpoint_is_a_400_with_the_code(self, rig: Rig) -> None:
        answer = rig.controls["push_subscribe"]({"endpoint": "https://elsewhere.test/x"})
        assert answer["ok"] is False
        assert answer["http_status"] == 400
        assert answer[CODE].startswith("push-refused")

    def test_a_shape_that_is_no_subscription_is_a_400(self, rig: Rig) -> None:
        assert rig.controls["push_subscribe"]({"endpoint": 5})["http_status"] == 400

    def test_unsubscribe_removes_it(self, rig: Rig) -> None:
        sub = subscription("two")
        rig.controls["push_subscribe"](sub)
        answer = rig.controls["push_unsubscribe"](sub["endpoint"])
        assert answer == {"ok": True, "removed": True}

    def test_unsubscribe_of_an_unknown_endpoint_is_still_ok(self, rig: Rig) -> None:
        assert rig.controls["push_unsubscribe"]("https://nowhere.test/")["removed"] is False

    def test_no_service_binds_no_control(self) -> None:
        assert push_controls(None) == {}


class TestOpening:
    def test_no_public_hostname_is_no_push(self, tmp_path: Path) -> None:
        assert relay_module.open_push(tmp_path, None, lambda: 1, Ledger(), switch_on=True) is None

    def test_no_arrivals_store_is_no_push(self, tmp_path: Path) -> None:
        opened = relay_module.open_push(tmp_path, HOST, None, Ledger(), switch_on=True)
        assert opened is None

    def test_the_subject_is_the_page_origin(self) -> None:
        assert relay_module.public_subject(" Gwen.Example.Test ") == SUBJECT

    def test_the_switch_and_a_public_hostname_open_it(self, tmp_path: Path) -> None:
        opened = relay_module.open_push(tmp_path, HOST, lambda: 1, Ledger(), switch_on=True)
        assert opened is not None
        assert opened.status()["enabled"] is True

    def test_a_public_hostname_without_the_switch_opens_nothing(self, tmp_path: Path) -> None:
        assert relay_module.open_push(tmp_path, HOST, lambda: 1, Ledger(), switch_on=False) is None
        assert list(tmp_path.iterdir()) == []

    def test_off_status_says_why_and_what_turns_it_on(self) -> None:
        status = relay_module.off_status(relay_module.OFF_SWITCH, missing=["X"])
        assert status["enabled"] is False
        assert status["reason"] == relay_module.OFF_SWITCH
        assert status["switch"] == relay_module.ENV_WEB_PUSH
        assert status["default"] == "off"
        assert status["missing"] == ["X"]
        assert status["turn_on_with"] == relay_module.TURN_ON_WITH


class TestTheSwitch:
    @pytest.mark.parametrize("word", ["on", "1", "true", "yes", " ON "])
    def test_the_words_that_turn_it_on(self, word: str) -> None:
        assert relay_module.push_switch(word) is True

    @pytest.mark.parametrize("word", [None, "", "off", "0", "false", "no", "maybe"])
    def test_anything_else_is_off(self, word: str | None) -> None:
        assert relay_module.push_switch(word) is False

    @pytest.mark.parametrize("word", [None, "", "on", "off", "no", "1"])
    def test_a_known_word_or_unset_is_valid(self, word: str | None) -> None:
        assert relay_module.push_switch_valid(word) is True

    def test_an_unknown_word_is_invalid(self) -> None:
        assert relay_module.push_switch_valid("maybe") is False

    def test_it_takes_the_words_of_the_proactive_switch(self) -> None:
        from embodiment.daemon import arrival_turns as at

        for word in ("on", "1", "true", "yes", "off", "maybe", ""):
            assert relay_module.push_switch(word) is at.proactive_switch(word)

    def test_the_reason_when_everything_is_set_is_none(self) -> None:
        assert relay_module.off_reason(True, True, HOST, True) is None

    def test_the_reasons_in_order(self) -> None:
        assert relay_module.off_reason(False, False, HOST, True) == relay_module.OFF_SWITCH_INVALID
        assert relay_module.off_reason(False, True, HOST, True) == relay_module.OFF_SWITCH
        assert relay_module.off_reason(True, True, None, True) == relay_module.OFF_NO_HOSTNAME
        assert relay_module.off_reason(True, True, HOST, False) == relay_module.OFF_NO_STORE

    def test_missing_names_each_unset_setting(self) -> None:
        both = [relay_module.ENV_WEB_PUSH, relay_module.ENV_PUBLIC_HOSTNAME]
        assert relay_module.missing_settings(False, None) == both
        assert relay_module.missing_settings(True, HOST) == []
