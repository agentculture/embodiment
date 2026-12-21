"""Part of the tests in ``test_arrivals_default.py``: status and live move."""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import default as df
from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from tests import _arrivals_default_support as _support
from tests._arrivals_default_support import (
    CONV_ID,
    EXISTS,
    K_DEFAULT,
    LIVE,
    LIVE_ID,
    SlowHost,
    conv_of,
    default_rig,
    with_live,
)
from tests.test_arrivals_inlet import EXISTING, Host, Rig

rig = _support.rig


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
