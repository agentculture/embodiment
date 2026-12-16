"""The default conversation for events starts as the conversation the operator is in (owner
decision, 2026-12-16).

With no default yet (or one that no longer exists), an event that names no conversation joins
the daemon's live conversation and makes it the default: no new conversation, no first row.
With no live conversation, or one another agent holds over the mesh, the event opens a new
conversation as before. A default that exists is never replaced by an event.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodiment.arrivals import default as df
from embodiment.arrivals import inlet as il
from tests.test_arrivals_default import CONV_ID, LIVE, LIVE_ID, conv_of, default_rig, with_live
from tests.test_arrivals_inlet import EXISTING, Rig

K_DEFAULT = "default"
ADOPTED = "live_adopted"
CREATED = "defaults_created"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return with_live(default_rig(tmp_path))


class TestTheFirstEventJoinsTheLiveConversation:
    def test_it_is_stored_in_the_live_conversation(self, rig: Rig) -> None:
        rig.send()
        assert conv_of(rig, "e1") == LIVE_ID

    def test_the_live_conversation_becomes_the_default(self, rig: Rig) -> None:
        rig.send()
        view = rig.inlet.default_view()
        assert view[CONV_ID] == LIVE_ID
        assert view[LIVE] is True

    def test_no_conversation_is_opened_and_no_first_row_written(self, rig: Rig) -> None:
        rig.send()
        assert rig.host.opened == []

    def test_it_is_counted_as_adopted_not_created(self, rig: Rig) -> None:
        rig.send()
        block = rig.inlet.status()[K_DEFAULT]
        assert block[ADOPTED] == 1
        assert block[CREATED] == 0
        assert block["sent_to_default"] == 1

    def test_the_file_says_how_it_was_set(self, rig: Rig, tmp_path: Path) -> None:
        rig.send()
        saved = json.loads((tmp_path / df.DEFAULT_NAME).read_text(encoding="utf-8"))
        assert saved[K_DEFAULT]["how"] == df.SET_BY_LIVE

    def test_the_event_is_announced_for_the_live_conversation(self, rig: Rig) -> None:
        rig.send()
        assert rig.host.published[0][1][CONV_ID] == LIVE_ID

    def test_a_live_conversation_with_no_log_yet_is_joined_too(self, tmp_path: Path) -> None:
        rig = default_rig(tmp_path)
        rig.host.live = LIVE_ID  # only the daemon knows it; the fake's history does not
        rig.send()
        assert conv_of(rig, "e1") == LIVE_ID


class TestTheDefaultThenStays:
    def test_later_events_stay_when_the_operator_opens_another_conversation(self, rig: Rig) -> None:
        rig.send()
        rig.host.live = "conv-next"
        rig.host.existing.add("conv-next")
        rig.send(id="e2")
        assert conv_of(rig, "e2") == LIVE_ID

    def test_an_existing_default_is_not_replaced_by_the_live_conversation(
        self, tmp_path: Path
    ) -> None:
        rig = default_rig(tmp_path)
        rig.send()
        first = conv_of(rig, "e1")
        with_live(rig)
        rig.send(id="e2")
        assert conv_of(rig, "e2") == first
        assert rig.inlet.status()[K_DEFAULT][ADOPTED] == 0

    def test_a_default_that_is_gone_is_replaced_by_the_live_conversation(self, rig: Rig) -> None:
        rig.send()
        rig.host.existing.discard(LIVE_ID)
        rig.host.live = "conv-next"
        rig.host.existing.add("conv-next")
        rig.send(id="e2")
        assert conv_of(rig, "e2") == "conv-next"
        assert rig.inlet.default_view()[CONV_ID] == "conv-next"


class TestWhatIsNeverAdopted:
    def test_with_no_live_conversation_a_new_one_is_opened(self, tmp_path: Path) -> None:
        rig = default_rig(tmp_path)
        rig.send()
        assert len(rig.host.opened) == 1
        assert rig.inlet.status()[K_DEFAULT][CREATED] == 1

    def test_a_live_conversation_another_agent_holds_is_not_adopted(self, rig: Rig) -> None:
        rig.host.agents.add(LIVE_ID)
        rig.send()
        assert conv_of(rig, "e1") != LIVE_ID
        assert len(rig.host.opened) == 1

    def test_a_live_id_of_the_wrong_shape_is_not_adopted(self, tmp_path: Path) -> None:
        rig = with_live(default_rig(tmp_path), "not an id")
        rig.send()
        assert conv_of(rig, "e1") != "not an id"

    def test_an_event_naming_a_side_conversation_adopts_nothing(self, rig: Rig) -> None:
        rig.send(conversation=EXISTING)
        assert conv_of(rig, "e1") == EXISTING
        assert rig.inlet.default_view()[CONV_ID] is None

    def test_an_event_that_is_dropped_adopts_nothing(self, rig: Rig) -> None:
        rig.send(time=1.0)
        assert rig.inlet.default_view()[CONV_ID] is None

    def test_a_live_conversation_that_changed_while_deciding_is_not_adopted(self, rig: Rig) -> None:
        """The agent check is made before the inlet's lock; the id is read again under it."""
        asked: list[str] = []

        def swap(conversation_id: str) -> bool:
            asked.append(conversation_id)
            rig.host.live = "conv-swapped"
            return False

        rig.host.agent_conversation = swap  # type: ignore[method-assign]
        rig.inlet = il.EventInlet(
            rig.store,
            rig.host.hooks(),
            wall=lambda: rig.clock.wall,
            monotonic=lambda: rig.clock.mono,
            default=df.DefaultConversation(None),
        )
        rig.send()
        assert asked == [LIVE_ID]
        assert conv_of(rig, "e1") not in (LIVE_ID, "conv-swapped")


class TestASaveThatFails:
    def test_the_live_conversation_is_still_held_and_recorded(self, tmp_path: Path) -> None:
        blocked = tmp_path / "a-file"
        blocked.write_text("x", encoding="utf-8")
        rig = with_live(Rig(tmp_path, default=df.DefaultConversation(blocked / df.DEFAULT_NAME)))
        rig.send()
        rig.send(id="e2")
        assert conv_of(rig, "e2") == LIVE_ID
        assert rig.host.recorded[0][0] == il.ARRIVALS_DEFAULT_SAVE_FAILED_CODE
