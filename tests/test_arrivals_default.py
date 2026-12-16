"""The one default conversation for relayed events (owner decision, 2026-12-15).

"1 default conversation by default, but side conversations allowed. Default conversation can
change (Move to another one or create a new one)". An event that names no conversation, or one
Gwen does not have, goes to the default; with none (or a default that no longer exists) the next
such event creates one and it becomes the default. The operator moves it, or opens a new one;
nothing in an event chooses it. The default is kept across a restart in a small versioned file.
The store is the real :class:`ArrivalStore`; the daemon's side is the fake host of
``tests/test_arrivals_inlet.py``.
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import default as df
from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from tests.test_arrivals_inlet import EXISTING, Host, Rig

CONV_ID = "conversation_id"
EXISTS = "exists"
LIVE = "live"
LIVE_ID = "conv-live"
K_DEFAULT = "default"
MISSING = "conv-nobody-has"
OTHER = "conv-other"


def default_rig(tmp_path: Path, host: Any = None) -> Rig:
    """A rig whose inlet keeps its default in the state file under *tmp_path*."""
    return Rig(tmp_path, host=host, default=df.DefaultConversation(tmp_path / df.DEFAULT_NAME))


def conv_of(rig: Rig, event_id: str) -> str:
    return rig.store.get(st.relay_key(event_id))[CONV_ID]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return default_rig(tmp_path)


class TestOneDefault:
    def test_three_events_with_no_conversation_share_one(self, rig: Rig) -> None:
        for event_id in ("e1", "e2", "e3"):
            rig.send(id=event_id)
        assert len({conv_of(rig, i) for i in ("e1", "e2", "e3")}) == 1

    def test_they_have_one_first_row(self, rig: Rig) -> None:
        for event_id in ("e1", "e2", "e3"):
            rig.send(id=event_id)
        assert len(rig.host.opened) == 1

    def test_the_conversation_they_share_is_the_default(self, rig: Rig) -> None:
        rig.send()
        assert rig.inlet.default_view()[CONV_ID] == conv_of(rig, "e1")

    def test_an_event_naming_a_conversation_gwen_has_goes_there(self, rig: Rig) -> None:
        rig.send()
        rig.send(id="e2", conversation=EXISTING)
        assert conv_of(rig, "e2") == EXISTING

    def test_it_does_not_change_the_default(self, rig: Rig) -> None:
        rig.send()
        before = rig.inlet.default_view()[CONV_ID]
        rig.send(id="e2", conversation=EXISTING)
        assert rig.inlet.default_view()[CONV_ID] == before

    def test_with_no_default_it_creates_none(self, rig: Rig) -> None:
        rig.send(conversation=EXISTING)
        assert rig.inlet.default_view()[CONV_ID] is None

    def test_a_named_conversation_gwen_lacks_falls_to_the_default(self, rig: Rig) -> None:
        rig.send()
        rig.send(id="e2", conversation=MISSING)
        assert conv_of(rig, "e2") == conv_of(rig, "e1")

    def test_a_deleted_default_is_replaced_by_a_new_one_on_the_next_event(self, rig: Rig) -> None:
        rig.send()
        first = conv_of(rig, "e1")
        rig.host.existing.discard(first)
        rig.send(id="e2")
        second = conv_of(rig, "e2")
        assert second != first
        assert rig.inlet.default_view()[CONV_ID] == second

    def test_the_replacement_gets_its_own_first_row(self, rig: Rig) -> None:
        rig.send()
        rig.host.existing.discard(conv_of(rig, "e1"))
        rig.send(id="e2")
        assert len(rig.host.opened) == 2

    def test_a_dropped_event_creates_no_default(self, rig: Rig) -> None:
        rig.send(time=1.0)
        assert rig.inlet.default_view()[CONV_ID] is None

    def test_a_duplicate_creates_no_second_row(self, rig: Rig) -> None:
        rig.send()
        rig.send()
        assert len(rig.host.opened) == 1

    def test_a_first_row_that_could_not_be_written_sets_no_default(self, tmp_path: Path) -> None:
        rig = default_rig(tmp_path, host=Host(opens=False))
        rig.send()
        assert rig.inlet.default_view()[CONV_ID] is None
        assert rig.host.recorded[0][0] == il.INLET_CONVERSATION_FAILED_CODE


class TestTheOperatorMovesIt:
    def test_a_move_then_an_event_goes_to_the_new_default(self, rig: Rig) -> None:
        rig.send()
        answer = rig.inlet.move_default(EXISTING)
        rig.send(id="e2")
        assert answer == {"ok": True, CONV_ID: EXISTING, EXISTS: True, LIVE: False}
        assert conv_of(rig, "e2") == EXISTING

    def test_events_already_stored_stay_where_they_are(self, rig: Rig) -> None:
        rig.send()
        first = conv_of(rig, "e1")
        rig.inlet.move_default(EXISTING)
        assert conv_of(rig, "e1") == first

    def test_a_move_writes_no_row(self, rig: Rig) -> None:
        rig.inlet.move_default(EXISTING)
        assert rig.host.opened == []

    def test_a_move_to_a_missing_conversation_is_refused(self, rig: Rig) -> None:
        answer = rig.inlet.move_default(MISSING)
        assert answer["ok"] is False
        assert answer["code"] == il.ARRIVALS_DEFAULT_MISSING_CODE
        assert answer["http_status"] == 404

    def test_it_changes_nothing(self, rig: Rig) -> None:
        rig.send()
        before = rig.inlet.default_view()
        rig.inlet.move_default(MISSING)
        assert rig.inlet.default_view() == before

    def test_a_move_to_an_agent_conversation_is_refused_and_changes_nothing(self, rig: Rig) -> None:
        """Review finding 9: a turn the daemon starts there would write into the session the
        mesh lane answers another agent from."""
        rig.send()
        before = rig.inlet.default_view()
        rig.host.agents.add(EXISTING)
        answer = rig.inlet.move_default(EXISTING)
        assert answer["ok"] is False
        assert answer["code"] == il.ARRIVALS_DEFAULT_AGENT_CODE
        assert answer["http_status"] == 409
        assert rig.inlet.default_view() == before

    @pytest.mark.parametrize("value", ["", None, 7])
    def test_a_move_to_no_id_is_refused_the_same_way(self, rig: Rig, value: Any) -> None:
        assert rig.inlet.move_default(value)["code"] == il.ARRIVALS_DEFAULT_MISSING_CODE

    def test_a_move_that_cannot_be_saved_is_refused_and_changes_nothing(
        self, tmp_path: Path
    ) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        rig = Rig(tmp_path, default=df.DefaultConversation(blocker / df.DEFAULT_NAME))
        answer = rig.inlet.move_default(EXISTING)
        assert answer["code"] == il.ARRIVALS_DEFAULT_SAVE_FAILED_CODE
        assert answer["http_status"] == 503
        assert rig.inlet.default_view()[CONV_ID] is None


class TestTheOperatorCreatesOne:
    def test_a_create_opens_a_conversation_that_becomes_the_default(self, rig: Rig) -> None:
        answer = rig.inlet.new_default()
        (made,) = rig.host.opened_for_events
        assert answer == {"ok": True, CONV_ID: made, EXISTS: True, LIVE: False}

    def test_its_first_row_is_the_operators_kind_not_an_events(self, rig: Rig) -> None:
        rig.inlet.new_default()
        assert rig.host.opened == []

    def test_a_create_then_an_event_goes_there(self, rig: Rig) -> None:
        rig.send()
        made = rig.inlet.new_default()[CONV_ID]
        rig.send(id="e2")
        assert conv_of(rig, "e2") == made

    def test_the_event_writes_no_second_row(self, rig: Rig) -> None:
        rig.inlet.new_default()
        rig.send()
        assert rig.host.opened == []

    def test_a_create_whose_row_fails_is_refused_and_changes_nothing(self, tmp_path: Path) -> None:
        rig = default_rig(tmp_path, host=Host(opens=False))
        answer = rig.inlet.new_default()
        assert answer["code"] == il.ARRIVALS_DEFAULT_OPEN_FAILED_CODE
        assert answer["http_status"] == 503
        assert rig.inlet.default_view()[CONV_ID] is None

    def test_without_the_hook_a_create_is_refused(self, tmp_path: Path) -> None:
        host = Host()
        hooks = il.InletHost(
            conversation_exists=host.conversation_exists,
            open_conversation=host.open_conversation,
            publish=host.publish,
            record=host.record,
        )
        inlet = il.EventInlet(st.ArrivalStore(tmp_path / st.ARRIVALS_NAME), hooks)
        assert inlet.new_default()["code"] == il.ARRIVALS_DEFAULT_OPEN_FAILED_CODE


class TestTheView:
    def test_no_default_yet(self, rig: Rig) -> None:
        assert rig.inlet.default_view() == {"ok": True, CONV_ID: None, EXISTS: False, LIVE: False}

    def test_a_default_that_no_longer_exists_says_so(self, rig: Rig) -> None:
        rig.send()
        rig.host.existing.discard(conv_of(rig, "e1"))
        view = rig.inlet.default_view()
        assert view[CONV_ID] == conv_of(rig, "e1")
        assert view[EXISTS] is False

    def test_the_controls_are_the_four_named(self, rig: Rig) -> None:
        controls = rig.inlet.default_controls()
        assert sorted(controls) == [
            "arrivals_default_get",
            "arrivals_default_live",
            "arrivals_default_move",
            "arrivals_default_new",
        ]


class TestTheStateFile:
    def test_the_default_survives_a_restart(self, rig: Rig, tmp_path: Path) -> None:
        rig.send()
        made = conv_of(rig, "e1")
        again = default_rig(tmp_path / "again")
        again.inlet = il.EventInlet(
            again.store,
            rig.host.hooks(),
            default=df.DefaultConversation(tmp_path / df.DEFAULT_NAME),
        )
        assert again.inlet.default_view()[CONV_ID] == made

    def test_it_is_written_with_its_version_and_mode_0600(self, rig: Rig, tmp_path: Path) -> None:
        rig.inlet.move_default(EXISTING)
        path = tmp_path / df.DEFAULT_NAME
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["version"] == df.FORMAT_VERSION
        assert saved[K_DEFAULT][CONV_ID] == EXISTING
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def test_it_says_how_the_default_was_set(self, rig: Rig, tmp_path: Path) -> None:
        rig.send()
        saved = json.loads((tmp_path / df.DEFAULT_NAME).read_text(encoding="utf-8"))
        assert saved[K_DEFAULT]["how"] == df.SET_BY_EVENT

    @pytest.mark.parametrize(
        "content",
        ["not json", json.dumps({"version": 99, K_DEFAULT: {CONV_ID: EXISTING}})],
    )
    def test_an_unreadable_or_other_version_file_means_no_default(
        self, tmp_path: Path, content: str
    ) -> None:
        (tmp_path / df.DEFAULT_NAME).write_text(content, encoding="utf-8")
        rig = default_rig(tmp_path)
        assert rig.inlet.default_view()[CONV_ID] is None

    def test_it_is_set_aside_not_overwritten(self, tmp_path: Path) -> None:
        (tmp_path / df.DEFAULT_NAME).write_text("not json", encoding="utf-8")
        rig = default_rig(tmp_path)
        rig.send()
        aside = tmp_path / (df.DEFAULT_NAME + ".unreadable")
        assert aside.read_text(encoding="utf-8") == "not json"

    def test_it_is_counted_and_recorded_once(self, tmp_path: Path) -> None:
        (tmp_path / df.DEFAULT_NAME).write_text("not json", encoding="utf-8")
        rig = default_rig(tmp_path)
        for event_id in ("e1", "e2"):
            rig.send(id=event_id)
        rig.inlet.default_view()
        codes = [code for code, _ in rig.host.recorded]
        assert codes.count(il.ARRIVALS_DEFAULT_UNREADABLE_CODE) == 1
        assert rig.inlet.status()[K_DEFAULT]["unreadable"] == 1

    def test_it_never_stops_the_inlet(self, tmp_path: Path) -> None:
        (tmp_path / df.DEFAULT_NAME).write_text("{", encoding="utf-8")
        rig = default_rig(tmp_path)
        assert rig.send()["outcome"] == il.ACCEPTED

    @pytest.mark.parametrize(
        "record",
        [{CONV_ID: 5}, {CONV_ID: "has space"}, "a string", {CONV_ID: "x" * 500}],
    )
    def test_a_record_of_the_wrong_shape_is_set_aside(self, tmp_path: Path, record: Any) -> None:
        body = {"version": df.FORMAT_VERSION, K_DEFAULT: record}
        (tmp_path / df.DEFAULT_NAME).write_text(json.dumps(body), encoding="utf-8")
        state = df.DefaultConversation(tmp_path / df.DEFAULT_NAME)
        assert state.get() is None
        assert state.unreadable == 1

    def test_a_saved_null_is_no_default_and_not_unreadable(self, tmp_path: Path) -> None:
        body = {"version": df.FORMAT_VERSION, K_DEFAULT: {CONV_ID: None}}
        (tmp_path / df.DEFAULT_NAME).write_text(json.dumps(body), encoding="utf-8")
        state = df.DefaultConversation(tmp_path / df.DEFAULT_NAME)
        assert state.get() is None
        assert state.unreadable == 0

    def test_without_a_path_it_is_kept_in_memory(self) -> None:
        state = df.DefaultConversation(None)
        assert state.set(EXISTING, df.SET_BY_OPERATOR)
        assert state.get() == EXISTING

    def test_an_event_default_that_cannot_be_saved_is_still_held(self, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        rig = Rig(tmp_path, default=df.DefaultConversation(blocker / df.DEFAULT_NAME))
        rig.send()
        rig.send(id="e2")
        assert conv_of(rig, "e1") == conv_of(rig, "e2")
        assert il.ARRIVALS_DEFAULT_SAVE_FAILED_CODE in [c for c, _ in rig.host.recorded]


class SlowHost(Host):
    """A host whose existence check takes a moment, so two events overlap."""

    def conversation_exists(self, conversation_id: str) -> bool:
        time.sleep(0.01)
        return super().conversation_exists(conversation_id)


class TestARace:
    def test_two_events_together_create_one_default(self, tmp_path: Path) -> None:
        rig = default_rig(tmp_path, host=SlowHost())
        start = threading.Barrier(2)

        def send(event_id: str) -> None:
            start.wait()
            rig.send(id=event_id)

        threads = [threading.Thread(target=send, args=(i,)) for i in ("e1", "e2")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
        assert len(rig.host.opened) == 1
        assert conv_of(rig, "e1") == conv_of(rig, "e2")


class TestStatus:
    def test_it_names_the_default_and_counts(self, rig: Rig) -> None:
        for event_id in ("e1", "e2"):
            rig.send(id=event_id)
        rig.send(id="e3", conversation=EXISTING)
        block = rig.inlet.status()[K_DEFAULT]
        assert block[CONV_ID] == conv_of(rig, "e1")
        assert block[EXISTS] is True
        assert block["sent_to_default"] == 2
        assert block["defaults_created"] == 1

    def test_it_counts_the_operators_changes(self, rig: Rig) -> None:
        rig.inlet.move_default(EXISTING)
        rig.inlet.new_default()
        block = rig.inlet.status()[K_DEFAULT]
        assert block["moves"] == 1
        assert block["defaults_created"] == 1

    def test_with_no_default_it_says_null(self, rig: Rig) -> None:
        block = rig.inlet.status()[K_DEFAULT]
        assert block[CONV_ID] is None
        assert block[EXISTS] is False

    def test_it_states_the_file_counters(self, rig: Rig) -> None:
        block = rig.inlet.status()[K_DEFAULT]
        assert block["unreadable"] == 0
        assert block["save_failures"] == 0


def with_live(rig: Rig, live: Any = LIVE_ID) -> Rig:
    """*rig*'s daemon has a live conversation (its id *live*, or none when None)."""
    rig.host.live = live
    if live is not None:
        rig.host.existing.add(live)
    return rig


class TestMoveToTheLiveConversation:
    def test_it_answers_the_live_id_as_the_default(self, rig: Rig) -> None:
        answer = with_live(rig).inlet.move_default_live()
        assert answer == {"ok": True, CONV_ID: LIVE_ID, EXISTS: True, LIVE: True}

    def test_an_event_with_no_conversation_then_lands_in_it(self, rig: Rig) -> None:
        with_live(rig).inlet.move_default_live()
        rig.send()
        assert conv_of(rig, "e1") == LIVE_ID

    def test_joining_it_writes_no_opening_row(self, rig: Rig) -> None:
        with_live(rig).inlet.move_default_live()
        rig.send()
        assert rig.host.opened == []
        assert rig.host.opened_for_events == []

    def test_live_is_true_in_the_view_afterwards(self, rig: Rig) -> None:
        with_live(rig).inlet.move_default_live()
        assert rig.inlet.default_view()[LIVE] is True

    def test_live_is_false_after_a_move_elsewhere(self, rig: Rig) -> None:
        with_live(rig).inlet.move_default_live()
        rig.inlet.move_default(EXISTING)
        assert rig.inlet.default_view()[LIVE] is False

    def test_live_is_false_when_the_live_conversation_changes(self, rig: Rig) -> None:
        with_live(rig).inlet.move_default_live()
        rig.host.live = "conv-live-next"
        assert rig.inlet.default_view()[LIVE] is False

    def test_live_is_false_with_no_live_conversation_even_for_no_default(self, rig: Rig) -> None:
        assert rig.inlet.default_view()[LIVE] is False

    def test_a_new_default_is_not_live(self, rig: Rig) -> None:
        assert with_live(rig).inlet.new_default()[LIVE] is False

    def test_no_live_conversation_is_refused_and_changes_nothing(self, rig: Rig) -> None:
        rig.inlet.move_default(EXISTING)
        answer = with_live(rig, None).inlet.move_default_live()
        assert answer == {"ok": False, "code": il.ARRIVALS_DEFAULT_MISSING_CODE, "http_status": 404}
        assert rig.inlet.default_view()[CONV_ID] == EXISTING

    def test_a_host_without_the_live_callable_refuses(self, tmp_path: Path) -> None:
        host = Host()
        hooks = il.InletHost(
            conversation_exists=host.conversation_exists,
            open_conversation=host.open_conversation,
            publish=host.publish,
            record=host.record,
        )
        inlet = il.EventInlet(st.ArrivalStore(tmp_path / st.ARRIVALS_NAME), hooks)
        assert inlet.move_default_live()["code"] == il.ARRIVALS_DEFAULT_MISSING_CODE

    def test_the_move_is_counted_and_status_says_live(self, rig: Rig) -> None:
        with_live(rig).inlet.move_default_live()
        block = rig.inlet.status()[K_DEFAULT]
        assert block[LIVE] is True
        assert block["moves"] == 1

    def test_a_failed_save_is_refused_and_changes_nothing(self, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        rig = with_live(Rig(tmp_path, default=df.DefaultConversation(blocker / df.DEFAULT_NAME)))
        assert rig.inlet.move_default_live()["code"] == il.ARRIVALS_DEFAULT_SAVE_FAILED_CODE
        assert rig.inlet.default_view()[CONV_ID] is None
