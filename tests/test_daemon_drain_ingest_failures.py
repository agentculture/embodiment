"""Part of the tests in ``test_daemon_drain.py``: ingest failures."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from embodiment import continuity
from embodiment import memory as mem
from embodiment.daemon import drain as dr
from embodiment.ingest.spool import Spool
from tests import _daemon_drain_support as _support
from tests._daemon_drain_support import (
    DAY,
    ISSUE,
    Clock,
    Recorder,
    _drain,
    _lifecycle,
    _newspaper,
    _normalised,
    _pocket,
    _recall_ids,
    _scope_file,
    _stored,
)

pytestmark = _support.pytestmark

_home = _support._home
clock = _support.clock
rec = _support.rec
room = _support.room
spool = _support.spool


def test_a_closed_memory_stalls_rather_than_failing_the_batch(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    room.close()
    assert spool.enqueue("ingest", _pocket("r1", 1)).ok
    report = _drain(spool, room, clock, rec).drain_once(1.0)
    assert report.stalled
    assert rec.codes() == [dr.APP_INGEST_RECORD_FAILED]
    assert mem.CODE_CLOSED in rec.calls[0][1]
    assert spool.status().pending == 1


# ── permanent refusals go to failed/ ─────────────────────────────────────


def test_an_invalid_record_fails_its_batch_but_the_rest_is_applied(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    records = _pocket("r1", 3)
    records[1] = dict(records[1], text="   ")
    assert spool.enqueue("ingest", records).ok
    assert spool.enqueue("forget", [{"id": "not a wire id"}]).ok
    assert spool.enqueue("forget", [{"source": "elsewhere", "source_id": "x"}]).ok
    assert spool.enqueue("ingest", _pocket("r2", 1)).ok
    report = _drain(spool, room, clock, rec).drain_once(5.0)

    assert len(report.batches_failed) == 3
    assert len(report.batches_done) == 1
    assert set(_stored(room)) == {"pocket.r1.fact.0", "pocket.r1.fact.2", "pocket.r2.fact.0"}
    failed = {p.name: json.loads(p.read_text("utf-8")) for p in sorted(spool.failed_dir.iterdir())}
    first = failed[f"{report.batches_failed[0]}.json"]
    assert "pocket.r1.fact.1" in first["reason"]
    assert "refused" in first["reason"]
    assert all("otters" not in json.dumps(body) for body in failed.values())
    codes = rec.codes()
    assert codes.count(dr.APP_INGEST_RECORD_REFUSED) == 3
    assert codes.count(dr.APP_INGEST_BATCH_FAILED) == 3


def test_an_unreadable_batch_is_recorded_as_failed(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    queued = spool.enqueue("ingest", _pocket("r1", 1))
    assert queued.ok
    (spool.inbox / f"{queued.batch_id}.json").write_text("{not json", "utf-8")
    _drain(spool, room, clock, rec).drain_once(1.0)
    assert rec.codes() == [dr.APP_INGEST_BATCH_FAILED]
    assert spool.status().failed == 1


def test_a_collapsed_record_is_recorded(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    first = _pocket("r1", 1)
    twin = _pocket("r2", 1)
    twin[0]["text"] = first[0]["text"]
    assert spool.enqueue("ingest", first).ok
    assert spool.enqueue("ingest", twin).ok
    d = _drain(spool, room, clock, rec)
    report = d.drain_once(5.0)
    assert len(report.batches_done) == 2
    assert rec.codes() == [dr.APP_INGEST_COLLAPSED]
    assert d.status()["records_collapsed"] == 1


def test_a_raising_record_sink_is_counted_not_propagated(
    spool: Spool, room: mem.RoomMemory, clock: Clock
) -> None:
    def broken(code: str, reason: str) -> None:
        raise RuntimeError("sink down")

    records = _pocket("r1", 1)
    records[0]["text"] = ""
    assert spool.enqueue("ingest", records).ok
    d = dr.Drain(spool, room, record=broken, clock=clock)
    report = d.drain_once(1.0)
    assert report.batches_failed
    assert d.status()["record_errors"] >= 1


# ── criterion 3: the same batch twice ────────────────────────────────────


def test_the_same_batch_twice_leaves_the_scope_file_identical(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    records = _pocket("r1", 4)
    d = _drain(spool, room, clock, rec)
    assert spool.enqueue("ingest", records).ok
    d.drain_once(5.0)
    once = _normalised(room)
    raw_once = _scope_file(room).read_bytes()
    room.recall("otters", deadline=5.0, mode="keyword")  # moves only store-owned fields

    clock.advance(DAY)
    assert spool.enqueue("ingest", records).ok
    report = d.drain_once(5.0)
    assert len(report.batches_done) == 1
    assert _normalised(room) == once
    assert len(once) == 4
    assert raw_once  # the scope file exists and is non-empty
    assert spool.status().done == 2
    assert rec.calls == []


def test_the_same_forget_twice_is_a_no_op(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    d = _drain(spool, room, clock, rec)
    assert spool.enqueue("ingest", _pocket("r1", 2)).ok
    assert spool.enqueue("forget", [{"source": "pocket", "source_id": "r1"}]).ok
    d.drain_once(5.0)
    once = _normalised(room)
    assert spool.enqueue("forget", [{"source": "pocket", "source_id": "r1"}]).ok
    assert spool.enqueue("forget", [{"id": "pocket:r1:fact:0"}]).ok
    assert len(d.drain_once(5.0).batches_done) == 2
    assert _normalised(room) == once
    assert rec.calls == []


# ── criterion 4: newspaper retention, injected clock ─────────────────────


def test_a_newspaper_item_is_recallable_at_29_days_and_archived_by_31(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    d = _drain(spool, room, clock, rec)
    assert spool.enqueue("ingest", _newspaper(ISSUE, 3)).ok
    assert spool.enqueue("ingest", _pocket("r1", 1)).ok
    d.drain_once(5.0)
    items = [f"newspaper.{ISSUE}.item.{i}" for i in range(3)]

    clock.advance(29 * DAY)
    report = d.drain_once(5.0)
    assert report.retention_archived == ()
    assert _recall_ids(room, "turtles") == items

    clock.advance(2 * DAY)
    report = d.drain_once(5.0)
    assert report.retention_archived == (ISSUE,)
    assert _recall_ids(room, "turtles") == []
    life = _lifecycle(room)
    assert all(life[i] == "archived" for i in items)
    assert life["pocket.r1.fact.0"] == "active"  # retention touches newspaper only
    assert d.status()["retention"]["tracked_issues"] == 0
    assert rec.calls == []


def test_retention_archives_on_day_30_and_not_on_day_29(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    older = "2026-08-31"
    d = _drain(spool, room, clock, rec, retention_interval_s=0.0)
    assert spool.enqueue("ingest", _newspaper(older, 1, "herons")).ok
    assert spool.enqueue("ingest", _newspaper(ISSUE, 1, "turtles")).ok
    d.drain_once(5.0)
    clock.advance(29 * DAY)  # 2026-09-30: ISSUE is 29 days old, `older` is 30
    report = d.drain_once(5.0)
    assert report.retention_archived == (older,)
    assert _recall_ids(room, "herons") == []
    assert _recall_ids(room, "turtles") == [f"newspaper.{ISSUE}.item.0"]


def test_retention_survives_a_restart_through_its_ledger(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    assert spool.enqueue("ingest", _newspaper(ISSUE, 2)).ok
    _drain(spool, room, clock, rec).drain_once(5.0)
    ledger = json.loads((spool.root / dr.RETENTION_LEDGER_NAME).read_text("utf-8"))
    assert ledger["issue_dates"] == [ISSUE]
    assert (spool.root / dr.RETENTION_LEDGER_NAME).stat().st_mode & 0o777 == 0o600

    clock.advance(31 * DAY)
    report = _drain(spool, room, clock, rec).drain_once(5.0)  # a fresh daemon
    assert report.retention_archived == (ISSUE,)
    assert _recall_ids(room, "turtles") == []
    ledger = json.loads((spool.root / dr.RETENTION_LEDGER_NAME).read_text("utf-8"))
    assert ledger["issue_dates"] == []


def test_retention_touches_the_store_only_when_an_issue_expired(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, monkeypatch
) -> None:
    calls: list[tuple] = []
    real = room.forget_source

    def spy(source, source_id, **kw):
        calls.append((source, source_id))
        return real(source, source_id, **kw)

    monkeypatch.setattr(room, "forget_source", spy)
    d = _drain(spool, room, clock, rec)
    assert spool.enqueue("ingest", _newspaper(ISSUE, 1)).ok
    for _ in range(28):
        d.drain_once(5.0)
        clock.advance(DAY)
    assert calls == []
    status = d.status()["retention"]
    assert status["next_check_at"] == pytest.approx(
        status["last_check_at"] + dr.RETENTION_INTERVAL_S
    )


def test_a_late_issue_already_past_retention_is_archived_at_once(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    d = _drain(spool, room, clock, rec)
    d.drain_once(5.0)  # the start-up check has run; the next is an hour away
    assert spool.enqueue("ingest", _newspaper("2026-07-01", 1)).ok
    report = d.drain_once(5.0)
    assert report.retention_archived == ("2026-07-01",)
    assert _recall_ids(room, "turtles") == []


def test_a_re_ingested_archived_issue_is_archived_again(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    d = _drain(spool, room, clock, rec)
    assert spool.enqueue("ingest", _newspaper(ISSUE, 1)).ok
    d.drain_once(5.0)
    clock.advance(31 * DAY)
    assert d.drain_once(5.0).retention_archived == (ISSUE,)
    assert spool.enqueue("ingest", _newspaper(ISSUE, 1)).ok
    # The upsert re-activates the item; the ledger marks retention due, same pass.
    assert d.drain_once(5.0).retention_archived == (ISSUE,)
    assert _recall_ids(room, "turtles") == []


def test_a_failed_retention_archive_is_recorded_and_retried(
    tmp_path: Path, spool: Spool, clock: Clock, rec: Recorder
) -> None:
    broken = {"on": False}

    def flaky_archive(record_id, **kw):
        if broken["on"]:
            raise OSError("synthetic")
        return continuity.archive(record_id, **kw)

    room = mem.RoomMemory(
        tmp_path / "store",
        scope="gwen",
        ingest_scope=mem.INGEST_SCOPE,
        seams=mem.MemorySeams(archive_fn=flaky_archive),
    )
    try:
        d = _drain(spool, room, clock, rec)
        assert spool.enqueue("ingest", _newspaper(ISSUE, 1)).ok
        d.drain_once(5.0)
        clock.advance(31 * DAY)
        broken["on"] = True
        assert d.drain_once(5.0).retention_archived == ()
        assert rec.codes() == [dr.APP_INGEST_RETENTION_FAILED]
        assert d.status()["retention"]["tracked_issues"] == 1
        broken["on"] = False
        clock.advance(dr.RETENTION_RETRY_S)
        assert d.drain_once(5.0).retention_archived == (ISSUE,)
    finally:
        room.close()


def test_an_undated_issue_is_recorded_once(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    records = _newspaper(ISSUE, 2)
    for r in records:
        r["metadata"]["issue_date"] = "Sept-first"
    assert spool.enqueue("ingest", records).ok
    assert spool.enqueue("ingest", records).ok
    d = _drain(spool, room, clock, rec)
    d.drain_once(5.0)
    assert rec.codes() == [dr.APP_INGEST_RETENTION_UNDATED]
    assert d.status()["retention"]["undated_issues"] == 1


def test_a_malformed_ledger_is_recorded(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    spool.root.mkdir(parents=True, mode=0o700)
    (spool.root / dr.RETENTION_LEDGER_NAME).write_text("[", "utf-8")
    _drain(spool, room, clock, rec).drain_once(1.0)
    assert rec.codes() == [dr.APP_INGEST_LEDGER]


def test_failed_entries_are_purged_on_the_retention_cadence(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    records = _pocket("r1", 1)
    records[0]["text"] = ""
    assert spool.enqueue("ingest", records).ok
    d = _drain(spool, room, clock, rec, retention_interval_s=0.0)
    d.drain_once(1.0)
    assert spool.status().failed == 1
    for p in spool.failed_dir.iterdir():
        old = clock() - 8 * DAY
        os.utime(p, (old, old))
    d.drain_once(1.0)
    assert spool.status().failed == 0
