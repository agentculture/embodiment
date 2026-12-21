"""Part of the tests in ``test_arrivals_store.py``: pruning and drops."""

from __future__ import annotations

import json

from embodiment.arrivals import store as st
from tests._arrivals_store_support import (
    DAY,
    E1,
    RUN_ID,
    START,
    Clock,
    _kept,
    _run_arrival,
    _write_count,
    add,
    make,
)


def test_the_run_readers_own_arrival_is_never_dropped_for_age(tmp_path):
    """Gwen down for more than a day: her own run's end still arrives (review M2)."""
    s = make(tmp_path)
    res = add(s, at=START - 3 * DAY, run_id=RUN_ID, origin=st.ORIGIN_RUN, kind="done")
    assert res.status == st.STORED
    assert s.status()["dropped_old"] == 0


# -- entered a completion (D5 t17): a note of its own, separate from seen --------------


def test_a_new_arrival_has_not_entered_a_completion(tmp_path):
    rec = add(make(tmp_path)).arrival
    assert rec["entered"] is False


def test_mark_entered_survives_a_restart_and_leaves_seen_alone(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s)
    assert s.mark_entered([E1, "unknown"]) == 1
    got = make(tmp_path, clock).get(E1)
    assert got["entered"] is True
    assert got["seen"] is False


def test_mark_entered_twice_changes_nothing_the_second_time(tmp_path, monkeypatch):
    s = make(tmp_path)
    add(s)
    s.mark_entered([E1])
    writes = []
    monkeypatch.setattr(s, "_save", lambda arrivals: writes.append(1) or True)
    assert s.mark_entered([E1]) == 0
    assert writes == []


def test_a_version_1_record_without_the_note_reads_as_not_entered(tmp_path):
    """The note is additive: a record written before it (format 1) is read, not set aside."""
    path = tmp_path / st.ARRIVALS_NAME
    record = {
        "level": st.URGENT,
        "origin": st.ORIGIN_RUN,
        "source": "run",
        "conversation_id": "c1",
        "run_id": RUN_ID,
        "kind": "question",
        "text": "which branch?",
        "at": START,
        "received_at": START,
        "seen": False,
        "gone": False,
    }
    path.write_text(json.dumps({"version": 1, "counters": {}, "arrivals": {"e1": record}}))
    s = make(tmp_path)
    assert s.get("e1")["entered"] is False
    assert s.unreadable == 0


def test_a_note_that_is_not_a_boolean_reads_as_not_entered(tmp_path):
    clock = Clock()
    add(make(tmp_path, clock))
    path = tmp_path / st.ARRIVALS_NAME
    body = json.loads(path.read_text())
    body["arrivals"][E1]["entered"] = "yes"
    path.write_text(json.dumps(body))
    assert make(tmp_path, clock).get(E1)["entered"] is False


# -- a dropped event writes nothing (review of t18, finding 4) -------------------------


def test_stale_drops_do_not_save_the_file(tmp_path, monkeypatch):
    s = make(tmp_path)
    add(s)
    writes = _write_count(s, monkeypatch)
    for n in range(20):
        assert add(s, event_id=f"old{n}", at=START - 2 * DAY).status == st.DROPPED_OLD
    assert writes == []
    assert s.status()["dropped_old"] == 20


def test_run_known_drops_do_not_save_the_file(tmp_path, monkeypatch):
    s = make(tmp_path, known={RUN_ID})
    add(s)
    writes = _write_count(s, monkeypatch)
    for n in range(20):
        assert add(s, event_id=f"k{n}", run_id=RUN_ID).status == st.DROPPED_RUN_KNOWN
    assert writes == []
    assert s.status()["dropped_run_known"] == 20


def test_the_drop_counts_reach_disk_with_the_next_save(tmp_path):
    s = make(tmp_path, known={RUN_ID})
    add(s, event_id="old", at=START - 2 * DAY)
    add(s, event_id="k", run_id=RUN_ID)
    add(s, event_id="e2")
    status = make(tmp_path).status()
    assert status["dropped_old"] == 1
    assert status["dropped_run_known"] == 1


def test_a_drop_whose_prune_removed_something_saves_once(tmp_path, monkeypatch):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s, event_id="old", at=clock.t)
    clock.t += 31 * DAY
    writes = _write_count(s, monkeypatch)
    assert add(s, event_id="late", at=clock.t - 2 * DAY).status == st.DROPPED_OLD
    assert writes == [1]
    assert make(tmp_path, clock).status()["dropped_old"] == 1


def test_a_seen_relayed_arrival_is_pruned_before_an_unseen_older_one(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=2)
    add(s, event_id="a")
    clock.t += 1
    add(s, event_id="b")
    s.mark_seen([st.relay_key("b")])
    clock.t += 1
    add(s, event_id="c")
    assert _kept(s) == [st.relay_key("a"), st.relay_key("c")]


def test_an_unseen_relayed_arrival_is_pruned_before_an_older_finished_runs(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=2, run_active=lambda run_id: False)
    _run_arrival(s, "r1")
    clock.t += 1
    add(s, event_id="a")
    clock.t += 1
    add(s, event_id="b")
    assert _kept(s) == ["r1", st.relay_key("b")]


def test_an_arrival_of_an_unfinished_run_is_never_pruned_by_the_cap(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1, run_active=lambda run_id: run_id == RUN_ID)
    _run_arrival(s, "r1")
    clock.t += 1
    _run_arrival(s, "r2")
    assert _kept(s) == ["r1", "r2"]


def test_an_arrival_of_a_finished_run_is_pruned_by_the_cap(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1, run_active=lambda run_id: False)
    _run_arrival(s, "r1")
    clock.t += 1
    _run_arrival(s, "r2")
    assert _kept(s) == ["r2"]


def test_without_a_run_book_a_runs_arrival_counts_as_unfinished(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1)
    _run_arrival(s, "r1")
    clock.t += 1
    add(s, event_id="a")
    assert _kept(s) == ["r1"]


def test_an_arrival_of_an_unfinished_run_is_not_pruned_for_age(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, run_active=lambda run_id: True)
    _run_arrival(s, "r1")
    clock.t += st.MAX_ARRIVAL_AGE_S + 1
    assert _kept(s) == ["r1"]


# -- a pruned relayed id is still a duplicate for a day --------------------------------


def test_a_pruned_relayed_id_is_still_a_duplicate(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1)
    add(s, event_id="e1")
    clock.t += 1
    add(s, event_id="e2")
    s.prune()
    assert s.get(E1) is None
    assert add(s, event_id="e1", at=clock.t).status == st.DUPLICATE


def test_the_inlet_knows_a_pruned_relayed_id(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1)
    add(s, event_id="e1")
    clock.t += 1
    add(s, event_id="e2")
    s.prune()
    assert s.has_relayed("e1") is True


def test_a_pruned_relayed_id_is_remembered_across_a_restart(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1)
    add(s, event_id="e1")
    clock.t += 1
    add(s, event_id="e2")
    s.prune()
    assert make(tmp_path, clock, max_kept=1).has_relayed("e1") is True


def test_a_remembered_id_keeps_only_its_time(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1)
    add(s, event_id="e1", text="the words")
    clock.t += 1
    add(s, event_id="e2")
    s.prune()
    body = json.loads((tmp_path / st.ARRIVALS_NAME).read_text())
    assert body["relay_ids"] == {"e1": START}


def test_a_remembered_id_is_forgotten_after_the_event_age(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1)
    add(s, event_id="e1")
    clock.t += 1
    add(s, event_id="e2")
    s.prune()
    clock.t = START + st.MAX_EVENT_AGE_S + 1
    assert s.has_relayed("e1") is False
    assert add(s, event_id="e1", at=clock.t).status == st.STORED


def test_the_remembered_ids_are_bounded(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=1, max_relay_ids=2)
    for n in range(5):
        add(s, event_id=f"e{n}", at=clock.t)
        s.prune()
        clock.t += 1
    assert [s.has_relayed(f"e{n}") for n in range(4)] == [False, False, True, True]


def test_a_relayed_arrival_pruned_for_age_is_not_remembered(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s)
    clock.t += st.MAX_ARRIVAL_AGE_S + 1
    s.prune()
    assert s.has_relayed("e1") is False
