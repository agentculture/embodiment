"""The event inlet's control (task ``t18`` of the D5 plan): a relayed event becomes one arrival.

Spec claims c31/h20 (the inlet and its dedupe), c76/h59 (an old event is dropped and
counted), c77/h60 (a run in the run book is dropped and counted) and c40 (an event names a
conversation, or goes to the one default conversation); obligation o1's store half. The
store is the real :class:`ArrivalStore` on disk; the daemon's side (conversations, bus,
wake-up) is a fake host that records what it was asked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st

OUTCOME = "outcome"
CONV_ID = "conversation_id"
LEVEL = "level"
SRC = "source"
RUN_1 = "run_1"
K_ACCEPTED = "accepted"
K_CAPPED = "capped"
K_REFUSED = "refused"
K_STALE = "stale"
FINISHED = "finished"
HTTP_STATUS = "http_status"
NOW = 1_800_000_000.0
EXISTING = "conv-existing"
SOURCE = "workflow-nightly"
TEXT = "the nightly workflow finished"
#: The store's key of the relayed event "e1", the id every send uses unless told.
E1 = st.relay_key("e1")


class Host:
    """What the daemon lends the inlet, recording every call."""

    def __init__(self, existing: tuple[str, ...] = (EXISTING,), opens: bool = True) -> None:
        self.existing = set(existing)
        self.opens = opens
        self.opened: list[tuple[str, str, str]] = []
        #: Conversations the operator opened for events (their own first row).
        self.opened_for_events: list[str] = []
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.recorded: list[tuple[str, str]] = []
        #: The live conversation's id, or None when the daemon has none.
        self.live: Optional[str] = None
        #: Conversations another agent holds over the mesh.
        self.agents: set[str] = set()

    def agent_conversation(self, conversation_id: str) -> bool:
        return conversation_id in self.agents

    def live_conversation(self) -> Optional[str]:
        return self.live

    def conversation_exists(self, conversation_id: str) -> bool:
        return conversation_id in self.existing

    def open_conversation(self, conversation_id: str, source: str, kind: str) -> bool:
        self.opened.append((conversation_id, source, kind))
        if self.opens:
            self.existing.add(conversation_id)
        return self.opens

    def open_for_events(self, conversation_id: str) -> bool:
        self.opened_for_events.append(conversation_id)
        if self.opens:
            self.existing.add(conversation_id)
        return self.opens

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        self.published.append((kind, data))

    def record(self, code: str, reason: str) -> None:
        self.recorded.append((code, reason))

    def hooks(self) -> il.InletHost:
        return il.InletHost(
            conversation_exists=self.conversation_exists,
            open_conversation=self.open_conversation,
            publish=self.publish,
            record=self.record,
            open_for_events=self.open_for_events,
            live_conversation=self.live_conversation,
            agent_conversation=self.agent_conversation,
        )


class Clock:
    def __init__(self) -> None:
        self.wall = NOW
        self.mono = 1000.0

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class Rig:
    def __init__(self, tmp_path: Path, host: Optional[Host] = None, **kw: Any) -> None:
        self.clock = Clock()
        self.host = host or Host()
        self.path = tmp_path / st.ARRIVALS_NAME
        self.runs: set[str] = set()
        self.store = st.ArrivalStore(
            self.path, clock=lambda: self.clock.wall, run_known=lambda run_id: run_id in self.runs
        )
        self.inlet = il.EventInlet(
            self.store,
            self.host.hooks(),
            wall=lambda: self.clock.wall,
            monotonic=lambda: self.clock.mono,
            **kw,
        )

    def send(self, **overrides: Any) -> dict[str, Any]:
        event: dict[str, Any] = {"id": "e1", SRC: SOURCE, "type": FINISHED, "text": TEXT}
        event.update(overrides)
        return self.inlet.accept(event)

    def on_disk(self) -> st.ArrivalStore:
        """The file read afresh, as a restarted daemon would."""
        return st.ArrivalStore(self.path, clock=lambda: self.clock.wall)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


# ── accepted: one arrival, on disk (c31, h20, o1) ──────────────────────────────────────


class TestAccepted:
    def test_a_new_id_answers_accepted(self, rig: Rig) -> None:
        assert rig.send() == {"ok": True, OUTCOME: il.ACCEPTED}

    def test_it_is_on_disk_when_the_answer_comes(self, rig: Rig) -> None:
        rig.send()
        record = rig.on_disk().get(E1)
        assert record["text"] == TEXT
        assert record[SRC] == SOURCE
        assert record["origin"] == st.ORIGIN_RELAY

    def test_its_type_is_the_arrivals_kind(self, rig: Rig) -> None:
        rig.send(type="workflow.finished")
        assert rig.store.get(E1)["kind"] == "workflow.finished"

    def test_its_run_id_is_kept(self, rig: Rig) -> None:
        rig.send(run_id="run_9")
        assert rig.store.get(E1)["run_id"] == "run_9"

    def test_it_is_unseen_and_not_read(self, rig: Rig) -> None:
        rig.send()
        record = rig.store.get(E1)
        assert record["seen"] is False
        assert record["entered"] is False

    def test_the_arrival_is_published_once_and_wakes_the_worker(self, rig: Rig) -> None:
        rig.send()
        ((kind, data),) = rig.host.published
        assert kind == il.ARRIVAL_EVENT
        assert data["id"] == E1
        assert data["seen"] is False
        assert data[SRC] == SOURCE
        assert data[LEVEL] == st.NORMAL

    def test_the_published_event_carries_no_text(self, rig: Rig) -> None:
        rig.send()
        assert TEXT not in repr(rig.host.published)

    def test_the_counter_moves(self, rig: Rig) -> None:
        rig.send()
        assert rig.inlet.status()[K_ACCEPTED] == 1


class TestTheTextLimit:
    def test_the_limit_is_one_number_shared_with_the_route(self) -> None:
        from embodiment.http import server

        assert server.INLET_TEXT_MAX_CHARS == st.MAX_TEXT_CHARS

    def test_a_text_at_the_limit_is_kept_whole(self, rig: Rig) -> None:
        text = "x" * st.MAX_TEXT_CHARS
        rig.send(text=text)
        assert rig.store.get(E1)["text"] == text

    def test_the_limit_is_more_than_the_old_two_thousand(self) -> None:
        assert st.MAX_TEXT_CHARS >= 4000


# ── a repeated id stores nothing (c31, h20, o1) ───────────────────────────────────────


class TestDuplicates:
    def test_the_same_id_again_answers_duplicate(self, rig: Rig) -> None:
        rig.send()
        assert rig.send(text="other words") == {"ok": True, OUTCOME: il.DUPLICATE}

    def test_it_stores_nothing_more_and_keeps_the_first_text(self, rig: Rig) -> None:
        rig.send()
        rig.send(text="other words")
        assert [a["arrival_id"] for a in rig.store.list()] == [E1]
        assert rig.store.get(E1)["text"] == TEXT

    def test_it_publishes_and_wakes_nothing_more(self, rig: Rig) -> None:
        rig.send()
        rig.send()
        assert len(rig.host.published) == 1

    def test_it_is_counted(self, rig: Rig) -> None:
        rig.send()
        rig.send()
        rig.send()
        status = rig.inlet.status()
        assert status[K_ACCEPTED] == 1
        assert status["duplicate"] == 2

    def test_a_duplicate_does_not_use_up_the_cap(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=2, source_cap=2)
        rig.send()
        for _ in range(5):
            rig.send()
        assert rig.send(id="e2")[OUTCOME] == il.ACCEPTED

    def test_a_duplicate_of_an_event_that_started_a_conversation_starts_no_second(
        self, rig: Rig
    ) -> None:
        rig.send()
        rig.send()
        assert len(rig.host.opened) == 1


# ── the level (the spec's default is normal) ──────────────────────────────────────────


class TestTheLevel:
    @pytest.mark.parametrize(LEVEL, [st.QUIET, st.NORMAL, st.URGENT])
    def test_a_known_level_is_kept(self, rig: Rig, level: str) -> None:
        rig.send(level=level)
        assert rig.store.get(E1)[LEVEL] == level

    @pytest.mark.parametrize(LEVEL, ["warning", "loud", "URGENT-ish"])
    def test_an_unknown_level_becomes_normal(self, rig: Rig, level: str) -> None:
        rig.send(level=level)
        assert rig.store.get(E1)[LEVEL] == st.NORMAL

    def test_an_absent_level_is_normal(self, rig: Rig) -> None:
        rig.send()
        assert rig.store.get(E1)[LEVEL] == st.NORMAL


# ── the event's time (c76, h59) ───────────────────────────────────────────────────────


class TestTheTime:
    def test_an_epoch_number_is_the_events_own_time(self, rig: Rig) -> None:
        rig.send(time=NOW - 60)
        assert rig.store.get(E1)["at"] == pytest.approx(NOW - 60)

    def test_an_iso_string_with_zulu_is_read(self, rig: Rig) -> None:
        rig.send(time="2027-01-15T08:00:00Z")  # 1_800_000_000 is 2027-01-15T08:00:00Z
        assert rig.store.get(E1)["at"] == pytest.approx(NOW)

    def test_an_iso_string_with_an_offset_is_read(self, rig: Rig) -> None:
        rig.send(time="2027-01-15T10:00:00+02:00")
        assert rig.store.get(E1)["at"] == pytest.approx(NOW)

    def test_an_iso_string_without_a_zone_is_utc(self, rig: Rig) -> None:
        rig.send(time="2027-01-15T08:00:00")
        assert rig.store.get(E1)["at"] == pytest.approx(NOW)

    def test_a_number_in_a_string_is_epoch_seconds(self, rig: Rig) -> None:
        rig.send(time=str(int(NOW) - 30))
        assert rig.store.get(E1)["at"] == pytest.approx(NOW - 30)

    def test_no_time_means_now(self, rig: Rig) -> None:
        rig.send()
        assert rig.store.get(E1)["at"] == pytest.approx(NOW)

    def test_an_unparseable_time_means_now(self, rig: Rig) -> None:
        rig.send(time="last tuesday")
        assert rig.store.get(E1)["at"] == pytest.approx(NOW)

    def test_a_time_in_the_future_is_now(self, rig: Rig) -> None:
        rig.send(time=NOW + 86400)
        assert rig.store.get(E1)["at"] == pytest.approx(NOW)

    def test_an_absurd_epoch_does_not_raise(self, rig: Rig) -> None:
        assert rig.send(time=1e300)["ok"] is True


class TestAnOldEvent:
    def test_an_event_older_than_the_age_is_dropped_and_counted(self, rig: Rig) -> None:
        old = NOW - st.MAX_EVENT_AGE_S - 1
        assert rig.send(time=old) == {"ok": True, OUTCOME: il.STALE}
        assert rig.store.list() == []
        assert rig.inlet.status()[K_STALE] == 1

    def test_the_age_is_the_stores_stated_age(self, rig: Rig) -> None:
        assert rig.inlet.status()["max_event_age_s"] == pytest.approx(st.MAX_EVENT_AGE_S)

    def test_an_event_just_inside_the_age_is_kept(self, rig: Rig) -> None:
        assert rig.send(time=NOW - st.MAX_EVENT_AGE_S + 5)[OUTCOME] == il.ACCEPTED

    def test_a_dropped_event_starts_no_conversation_and_publishes_nothing(self, rig: Rig) -> None:
        rig.send(time=NOW - st.MAX_EVENT_AGE_S - 1)
        assert rig.host.opened == []
        assert rig.host.published == []

    def test_a_replay_of_history_is_all_dropped(self, rig: Rig) -> None:
        old = NOW - 30 * 24 * 3600
        outcomes = [rig.send(id=f"old-{i}", time=old + i)[OUTCOME] for i in range(10)]
        assert outcomes == [il.STALE] * 10
        assert rig.inlet.status()[K_STALE] == 10
        assert rig.inlet.status()[K_ACCEPTED] == 0


class TestARunInTheRunBook:
    def test_a_relayed_event_about_a_known_run_is_dropped_and_counted(self, rig: Rig) -> None:
        rig.runs.add(RUN_1)
        assert rig.send(run_id=RUN_1) == {"ok": True, OUTCOME: il.RUN_KNOWN}
        assert rig.store.list() == []
        assert rig.inlet.status()["run_known"] == 1

    def test_an_event_about_another_run_is_kept(self, rig: Rig) -> None:
        rig.runs.add(RUN_1)
        assert rig.send(run_id="run_2")[OUTCOME] == il.ACCEPTED

    def test_a_dropped_event_starts_no_conversation_and_publishes_nothing(self, rig: Rig) -> None:
        rig.runs.add(RUN_1)
        rig.send(run_id=RUN_1)
        assert rig.host.opened == []
        assert rig.host.published == []


# ── the cap (a relay that floods) ─────────────────────────────────────────────────────


class TestTheCap:
    def test_the_numbers_are_named_constants(self) -> None:
        assert il.MAX_EVENTS_PER_WINDOW == 60
        assert il.MAX_EVENTS_PER_SOURCE_PER_WINDOW == 20
        assert il.CAP_WINDOW_S == pytest.approx(600.0)

    def test_the_total_cap_refuses_the_next_with_a_declared_outcome(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=3, source_cap=3)
        for i in range(3):
            assert rig.send(id=f"e{i}", source=f"s{i}")[OUTCOME] == il.ACCEPTED
        assert rig.send(id="e9", source="s9") == {"ok": True, OUTCOME: il.CAPPED}

    def test_a_capped_event_stores_nothing_and_is_counted(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        rig.send(id="e2")
        assert [a["arrival_id"] for a in rig.store.list()] == [E1]
        assert rig.inlet.status()[K_CAPPED] == 1

    def test_a_capped_event_starts_no_conversation_and_publishes_nothing(
        self, tmp_path: Path
    ) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        rig.send(id="e2")
        assert len(rig.host.opened) == 1
        assert len(rig.host.published) == 1

    def test_one_source_cannot_use_the_whole_total(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=10, source_cap=2)
        rig.send(id="a1")
        rig.send(id="a2")
        assert rig.send(id="a3")[OUTCOME] == il.CAPPED
        assert rig.send(id="b1", source="another")[OUTCOME] == il.ACCEPTED

    def test_the_window_slides(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        assert rig.send(id="e2")[OUTCOME] == il.CAPPED
        rig.clock.advance(il.CAP_WINDOW_S + 1)
        assert rig.send(id="e3")[OUTCOME] == il.ACCEPTED

    def test_a_capped_id_may_be_sent_again_later(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        rig.send(id="e2")
        rig.clock.advance(il.CAP_WINDOW_S + 1)
        assert rig.send(id="e2")[OUTCOME] == il.ACCEPTED

    def test_a_dropped_stale_event_does_not_use_up_the_cap(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        for i in range(5):
            rig.send(id=f"old{i}", time=NOW - st.MAX_EVENT_AGE_S - 10)
        assert rig.send()[OUTCOME] == il.ACCEPTED

    def test_a_flood_keeps_the_store_to_the_cap(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=5, source_cap=5)
        for i in range(200):
            rig.send(id=f"f{i}")
        assert len(rig.store.list()) == 5
        assert rig.inlet.status()[K_CAPPED] == 195

    def test_many_sources_do_not_grow_the_books_without_bound(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=5, source_cap=5)
        for i in range(300):
            rig.send(id=f"f{i}", source=f"s{i}")
            rig.clock.advance(il.CAP_WINDOW_S)
        assert rig.inlet.status()["sources_tracked"] <= 5


# ── a refusal with its declared code ──────────────────────────────────────────────────


class TestRefusals:
    def test_an_event_the_store_calls_invalid_is_a_400(self, rig: Rig) -> None:
        assert rig.send(id="x" * 400) == {
            "ok": False,
            "code": il.INLET_BAD_EVENT_CODE,
            HTTP_STATUS: 400,
        }
        assert rig.inlet.status()[K_REFUSED] == 1

    def test_a_store_that_cannot_save_is_a_503_so_the_relay_retries(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(st.ArrivalStore, "_save", lambda self, arrivals: False)
        assert rig.send() == {
            "ok": False,
            "code": il.INLET_STORE_FAILED_CODE,
            HTTP_STATUS: 503,
        }
        assert rig.inlet.status()[K_REFUSED] == 1
        assert rig.host.recorded[0][0] == il.INLET_STORE_FAILED_CODE
        assert rig.host.published == []

    def test_a_failed_save_is_not_a_duplicate_on_the_retry(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with monkeypatch.context() as broken:
            broken.setattr(st.ArrivalStore, "_save", lambda self, arrivals: False)
            rig.send()
        assert rig.send()[OUTCOME] == il.ACCEPTED

    def test_no_store_is_a_503(self) -> None:
        inlet = il.EventInlet(None, Host().hooks())
        result = inlet.accept({"id": "e", SRC: "s", "type": "t", "text": "x"})
        assert result["ok"] is False
        assert result[HTTP_STATUS] == 503

    def test_a_failure_in_the_host_does_not_lose_the_arrival(self, tmp_path: Path) -> None:
        host = Host(opens=False)
        rig = Rig(tmp_path, host=host)
        assert rig.send()[OUTCOME] == il.ACCEPTED
        assert rig.store.get(E1) is not None
        assert host.recorded[0][0] == il.INLET_CONVERSATION_FAILED_CODE


# ── the conversation (c40) ────────────────────────────────────────────────────────────


class TestTheConversation:
    def test_an_event_that_names_none_starts_a_new_one(self, rig: Rig) -> None:
        rig.send()
        ((conversation, source, kind),) = rig.host.opened
        assert rig.store.get(E1)[CONV_ID] == conversation
        assert source == SOURCE
        assert kind == FINISHED

    def test_the_new_conversation_has_an_id_the_history_can_read(self, rig: Rig) -> None:
        rig.send()
        conversation = rig.store.get(E1)[CONV_ID]
        assert len(conversation) == 32  # the session id's own shape: 16 random bytes in hex
        assert set(conversation) <= set("0123456789abcdef")

    def test_two_events_that_name_none_share_the_default(self, rig: Rig) -> None:
        """Owner decision 2026-12-15: one default conversation, not one per event."""
        rig.send()
        rig.send(id="e2")
        first, second = (rig.store.get(st.relay_key(i))[CONV_ID] for i in ("e1", "e2"))
        assert first == second

    def test_an_event_that_names_one_gwen_has_goes_there(self, rig: Rig) -> None:
        rig.send(conversation=EXISTING)
        assert rig.store.get(E1)[CONV_ID] == EXISTING
        assert rig.host.opened == []

    def test_an_event_that_names_one_gwen_lacks_goes_to_the_default(self, rig: Rig) -> None:
        rig.send(conversation="conv-nobody-has")
        assert rig.store.get(E1)[CONV_ID] != "conv-nobody-has"
        assert len(rig.host.opened) == 1

    def test_the_arrival_is_on_disk_before_the_conversation_is_opened(self, tmp_path: Path) -> None:
        seen: list[Any] = []
        host = Host()
        rig = Rig(tmp_path, host=host)
        original = host.open_conversation

        def look(conversation_id: str, source: str, kind: str) -> bool:
            seen.append(rig.on_disk().get(E1))
            return original(conversation_id, source, kind)

        host.open_conversation = look  # type: ignore[method-assign]
        rig.inlet = il.EventInlet(
            rig.store,
            host.hooks(),
            wall=lambda: rig.clock.wall,
            monotonic=lambda: rig.clock.mono,
        )
        rig.send()
        assert seen[0] is not None

    def test_the_published_event_names_the_conversation(self, rig: Rig) -> None:
        rig.send(conversation=EXISTING)
        ((_, data),) = rig.host.published
        assert data[CONV_ID] == EXISTING


class TestTheRowText:
    def test_it_carries_no_free_text_from_the_event(self) -> None:
        row = il.conversation_row_text("a source\nwith [brackets] and `ticks`", "type; drop table")
        assert "\n" not in row
        assert "[" not in row
        assert "`" not in row
        assert ";" not in row

    def test_it_is_bounded(self) -> None:
        assert len(il.conversation_row_text("s" * 500, "t" * 500)) < 300

    def test_it_says_an_event_arrived(self) -> None:
        assert "event" in il.conversation_row_text("workflow", FINISHED).lower()


class TestStatus:
    def test_every_counter_the_instruction_names_is_there(self, rig: Rig) -> None:
        status = rig.inlet.status()
        for name in (K_ACCEPTED, "duplicate", K_REFUSED, K_STALE, K_CAPPED, "run_known"):
            assert status[name] == 0

    def test_the_cap_is_stated(self, rig: Rig) -> None:
        cap = rig.inlet.status()["cap"]
        assert cap["total"] == il.MAX_EVENTS_PER_WINDOW
        assert cap["per_source"] == il.MAX_EVENTS_PER_SOURCE_PER_WINDOW
        assert cap["window_s"] == pytest.approx(il.CAP_WINDOW_S)
