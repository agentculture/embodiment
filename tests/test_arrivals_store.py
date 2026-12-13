import json
import os
import stat

from embodiment.arrivals import store as st

DAY = 24 * 3600.0
START = 10_000_000.0
RELAY_SOURCE = "relay"
RUN_ID = "run-1"
#: The store's key of the relayed event "e1" (the helper below relays by default).
E1 = st.relay_key("e1")


class Clock:
    def __init__(self, t=START):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path, clock=None, known=(), **kw):
    return st.ArrivalStore(
        tmp_path / st.ARRIVALS_NAME,
        clock or Clock(),
        run_known=lambda rid: rid in known,
        **kw,
    )


def add(s, event_id="e1", at=START, **kw):
    args = {"level": st.NORMAL, "source": RELAY_SOURCE, "text": "hello"}
    args.update(kw)
    return s.add(event_id, at=at, **args)


def test_written_to_disk_before_ack_0600_with_version(tmp_path):
    s = make(tmp_path)
    res = add(s, conversation_id="c1")
    path = tmp_path / st.ARRIVALS_NAME
    assert res.status == st.STORED
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    on_disk = json.loads(path.read_text())
    assert on_disk["version"] == st.FORMAT_VERSION
    assert E1 in on_disk["arrivals"]


def test_keeps_level_source_conversation_seen_and_time_across_restart(tmp_path):
    clock = Clock()
    add(make(tmp_path, clock), level=st.URGENT, conversation_id="c1", at=START - 5)
    got = make(tmp_path, clock).get(E1)
    assert got["level"] == st.URGENT
    assert got["source"] == RELAY_SOURCE
    assert got["conversation_id"] == "c1"
    assert got["seen"] is False
    assert got["at"] == START - 5
    assert got["received_at"] == START


def test_seen_state_survives_restart(tmp_path):
    s = make(tmp_path)
    add(s)
    assert s.mark_seen([E1, "nope"]) == 1
    assert s.mark_seen([E1]) == 0
    again = make(tmp_path)
    assert again.get(E1)["seen"] is True
    assert again.unseen_count() == 0


def test_duplicate_event_id_is_kept_once_and_counted(tmp_path):
    s = make(tmp_path)
    add(s)
    res = add(s, text="other")
    assert res.status == st.DUPLICATE
    assert res.ok
    assert len(s.list()) == 1
    assert s.get(E1)["text"] == "hello"
    assert s.status()["duplicates"] == 1


def test_event_older_than_the_age_is_dropped_and_counted(tmp_path):
    s = make(tmp_path)
    res = add(s, at=START - st.MAX_EVENT_AGE_S - 1)
    assert res.status == st.DROPPED_OLD
    assert s.list() == []
    assert s.status()["dropped_old"] == 1


def test_event_at_the_age_is_kept(tmp_path):
    assert add(make(tmp_path), at=START - st.MAX_EVENT_AGE_S).status == st.STORED


def test_relayed_run_event_for_a_known_run_is_dropped_and_counted(tmp_path):
    s = make(tmp_path, known={RUN_ID})
    res = add(s, run_id=RUN_ID)
    assert res.status == st.DROPPED_RUN_KNOWN
    assert s.list() == []
    assert s.status()["dropped_run_known"] == 1


def test_run_readers_own_arrival_is_not_dropped_for_its_run_id(tmp_path):
    s = make(tmp_path, known={RUN_ID})
    res = add(s, run_id=RUN_ID, origin=st.ORIGIN_RUN, kind="question")
    assert res.status == st.STORED


def test_relayed_event_for_an_unknown_run_is_kept(tmp_path):
    assert add(make(tmp_path, known={"other"}), run_id=RUN_ID).status == st.STORED


def test_arrival_past_its_bound_is_pruned_and_counted(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s)
    clock.t += st.MAX_ARRIVAL_AGE_S + 1
    assert s.list() == []
    assert make(tmp_path, clock).get(E1) is None
    assert s.status()["pruned"] == 1


def test_arrival_within_its_bound_is_kept(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s)
    clock.t += st.MAX_ARRIVAL_AGE_S
    assert len(s.list()) == 1


def test_prune_method_applies_the_bound(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s)
    clock.t += st.MAX_ARRIVAL_AGE_S + 1
    assert s.prune() == 1
    assert s.prune() == 0


def test_count_cap_prunes_the_oldest(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock, max_kept=2)
    for n in range(3):
        add(s, event_id=f"e{n}", at=clock.t)
        clock.t += 1
    assert [a["arrival_id"] for a in s.list()] == [st.relay_key("e1"), st.relay_key("e2")]


def test_run_past_the_core_retention_is_shown_as_gone_not_failed(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s, run_id=RUN_ID, origin=st.ORIGIN_RUN, kind="failed")
    add(s, event_id="e2", run_id="run-2", origin=st.ORIGIN_RUN)
    clock.t += st.RUN_RETENTION_S + 1
    assert st.past_retention(START, clock.t)
    assert s.mark_run_gone(RUN_ID) == 1
    assert s.mark_run_gone(RUN_ID) == 0
    got = make(tmp_path, clock).get("e1")
    assert got["gone"] is True
    assert got["kind"] == "failed"
    assert make(tmp_path, clock).get("e2")["gone"] is False


def test_a_run_inside_retention_is_not_past_it():
    assert not st.past_retention(START, START + st.RUN_RETENTION_S)


def test_list_since_and_unseen_only(tmp_path):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s, event_id="a", at=clock.t)
    clock.t += 10
    add(s, event_id="b", at=clock.t)
    s.mark_seen([st.relay_key("a")])
    assert [a["arrival_id"] for a in s.list(since=START)] == [st.relay_key("b")]
    assert [a["arrival_id"] for a in s.list(unseen_only=True)] == [st.relay_key("b")]
    assert s.status()["unseen"] == 1


def test_invalid_input_is_refused(tmp_path):
    s = make(tmp_path)
    assert add(s, level="loud").status == st.INVALID
    assert add(s, event_id="").status == st.INVALID
    assert add(s, source="").status == st.INVALID
    assert add(s, origin="mars").status == st.INVALID
    assert add(s, at="now").status == st.INVALID
    assert add(s, run_id=5).status == st.INVALID
    assert s.list() == []


def test_text_is_bounded(tmp_path):
    s = make(tmp_path)
    add(s, text="x" * (st.MAX_TEXT_CHARS + 50))
    assert len(s.get(E1)["text"]) == st.MAX_TEXT_CHARS


def test_corrupt_file_is_set_aside_and_start_empty(tmp_path):
    path = tmp_path / st.ARRIVALS_NAME
    path.write_text("{not json")
    s = make(tmp_path)
    assert s.list() == []
    assert s.unreadable == 1
    assert (tmp_path / f"{st.ARRIVALS_NAME}.unreadable").exists()


def test_other_format_version_is_left_unread(tmp_path):
    path = tmp_path / st.ARRIVALS_NAME
    path.write_text(json.dumps({"version": st.FORMAT_VERSION + 1, "arrivals": {}}))
    s = make(tmp_path)
    assert s.list() == []
    assert s.unreadable == 1
    assert (tmp_path / f"{st.ARRIVALS_NAME}.unreadable").exists()


def test_invalid_stored_record_is_skipped(tmp_path):
    path = tmp_path / st.ARRIVALS_NAME
    body = {"version": st.FORMAT_VERSION, "arrivals": {"bad": {"level": "x"}}}
    path.write_text(json.dumps(body))
    assert make(tmp_path).list() == []


def test_save_failure_is_a_value_and_nothing_is_kept(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    s = st.ArrivalStore(blocker / st.ARRIVALS_NAME, Clock())
    res = add(s)
    assert res.status == st.SAVE_FAILED
    assert not res.ok
    assert s.list() == []
    assert s.save_failures >= 1


def test_save_fsyncs_the_file_before_the_replace_and_the_directory_after(tmp_path, monkeypatch):
    calls = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(st.os, "fsync", lambda fd: calls.append("fsync") or real_fsync(fd))
    monkeypatch.setattr(
        st.os, "replace", lambda a, b: calls.append("replace") or real_replace(a, b)
    )
    assert add(make(tmp_path)).status == st.STORED
    assert calls == ["fsync", "replace", "fsync"]


def _write_count(s, monkeypatch):
    writes = []
    real = s._save
    monkeypatch.setattr(s, "_save", lambda arrivals: writes.append(1) or real(arrivals))
    return writes


def test_a_duplicate_does_not_rewrite_the_file(tmp_path, monkeypatch):
    s = make(tmp_path)
    add(s)
    writes = _write_count(s, monkeypatch)
    for _ in range(3):
        assert add(s).status == st.DUPLICATE
    assert writes == []
    assert s.status()["duplicates"] == 3


def test_a_duplicate_that_prunes_something_saves_once(tmp_path, monkeypatch):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s, event_id="old", at=clock.t)
    clock.t += 20 * DAY
    add(s, event_id="e2", at=clock.t)
    clock.t += 11 * DAY
    writes = _write_count(s, monkeypatch)
    assert add(s, event_id="e2", at=clock.t).status == st.DUPLICATE
    assert writes == [1]
    assert make(tmp_path, clock).get(st.relay_key("old")) is None


def test_the_duplicate_count_reaches_disk_with_the_next_save(tmp_path):
    s = make(tmp_path)
    add(s)
    add(s)
    add(s, event_id="e2")
    assert make(tmp_path).status()["duplicates"] == 1


def test_a_read_that_prunes_nothing_does_not_write(tmp_path, monkeypatch):
    s = make(tmp_path)
    add(s)
    writes = _write_count(s, monkeypatch)
    s.list()
    s.unseen_count()
    assert writes == []


def test_a_read_that_prunes_something_writes_once(tmp_path, monkeypatch):
    clock = Clock()
    s = make(tmp_path, clock)
    add(s)
    clock.t += 31 * DAY
    writes = _write_count(s, monkeypatch)
    assert s.list() == []
    assert writes == [1]


def test_an_overlong_event_id_is_refused_not_truncated(tmp_path):
    s = make(tmp_path)
    prefix = "x" * st.MAX_FIELD_CHARS
    assert add(s, event_id=prefix + "a").status == st.INVALID
    assert add(s, event_id=prefix + "b").status == st.INVALID
    assert add(s, event_id=prefix).status == st.STORED
    assert [a["arrival_id"] for a in s.list()] == [st.relay_key(prefix)]


def test_overlong_run_or_conversation_ids_are_refused(tmp_path):
    s = make(tmp_path)
    too_long = "y" * (st.MAX_FIELD_CHARS + 1)
    assert add(s, run_id=too_long).status == st.INVALID
    assert add(s, conversation_id=too_long).status == st.INVALID
    assert s.list() == []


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


# -- what the count cap prunes first (review of t18, finding 5) -------------------------


def _run_arrival(s, event_id, run_id=RUN_ID, at=START):
    return add(s, event_id=event_id, at=at, run_id=run_id, origin=st.ORIGIN_RUN, kind="question")


def _kept(s):
    return [a["arrival_id"] for a in s.list()]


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
