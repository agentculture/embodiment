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

from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import default as df
from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from tests import _arrivals_default_support as _support
from tests._arrivals_default_support import (  # noqa: F401  (re-exported for other tests)
    CONV_ID,
    EXISTS,
    K_DEFAULT,
    LIVE,
    LIVE_ID,
    MISSING,
    OTHER,
    SlowHost,
    conv_of,
    default_rig,
    with_live,
)
from tests.test_arrivals_inlet import EXISTING, Host, Rig

rig = _support.rig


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
