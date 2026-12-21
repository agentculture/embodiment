"""The event inlet's control (task ``t18`` of the D5 plan): a relayed event becomes one arrival.

Spec claims c31/h20 (the inlet and its dedupe), c76/h59 (an old event is dropped and
counted), c77/h60 (a run in the run book is dropped and counted) and c40 (an event names a
conversation, or goes to the one default conversation); obligation o1's store half. The
store is the real :class:`ArrivalStore` on disk; the daemon's side (conversations, bus,
wake-up) is a fake host that records what it was asked.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from tests import _arrivals_inlet_support as _support
from tests._arrivals_inlet_support import (  # noqa: F401  (re-exported for other tests)
    CONV_ID,
    E1,
    EXISTING,
    FINISHED,
    HTTP_STATUS,
    K_ACCEPTED,
    K_CAPPED,
    K_REFUSED,
    K_STALE,
    LEVEL,
    NOW,
    OUTCOME,
    RUN_1,
    SOURCE,
    SRC,
    TEXT,
    Clock,
    Host,
    Rig,
)

rig = _support.rig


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
