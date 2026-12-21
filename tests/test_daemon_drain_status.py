"""Part of the tests in ``test_daemon_drain.py``: status and clock."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodiment import continuity
from embodiment import memory as mem
from embodiment.daemon import drain as dr
from embodiment.ingest.spool import Spool
from tests import _daemon_drain_support as _support
from tests._daemon_drain_support import DAY, Clock, Recorder, _drain, _pocket

pytestmark = _support.pytestmark

_home = _support._home
clock = _support.clock
rec = _support.rec
room = _support.room
spool = _support.spool


# ── status ───────────────────────────────────────────────────────────────


def test_status_reports_the_inbox_and_the_counters(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    d = _drain(spool, room, clock, rec)
    assert spool.enqueue("ingest", _pocket("r1", 2)).ok
    before = d.status()
    assert before["inbox"]["pending"] == 1
    assert before["last_pass_at"] is None
    d.drain_once(5.0)
    after = d.status()
    assert after["inbox"] == {
        "pending": 0,
        "done": 1,
        "failed": 0,
        "oldest_pending_age_s": None,
    }
    assert after["batches_done"] == 1
    assert after["records_written"] == 2
    assert after["stalled"] is False
    assert after["stall_code"] is None
    assert after["retention"]["days"] == dr.RETENTION_DAYS
    json.dumps(after)  # serialisable for the daemon's status()


def test_a_concurrent_pass_returns_at_once(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    d = _drain(spool, room, clock, rec)
    d._lock.acquire()
    try:
        assert d.drain_once(1.0) == dr.DrainReport()
    finally:
        d._lock.release()
    assert d.status()["busy_skips"] == 1


def test_a_clock_stepped_backwards_does_not_stretch_a_backoff(
    tmp_path: Path, spool: Spool, clock: Clock, rec: Recorder
) -> None:
    broken = {"on": True}

    def flaky(record, **kw):
        if broken["on"]:
            raise OSError("synthetic")
        return continuity.remember(record, **kw)

    room = mem.RoomMemory(
        tmp_path / "store",
        scope="gwen",
        ingest_scope=mem.INGEST_SCOPE,
        seams=mem.MemorySeams(remember_fn=flaky),
    )
    try:
        assert spool.enqueue("ingest", _pocket("r1", 1)).ok
        d = _drain(spool, room, clock, rec)
        assert d.drain_once(1.0).stalled
        broken["on"] = False
        clock.advance(-DAY)  # the wall clock steps back a day
        assert len(d.drain_once(5.0).batches_done) == 1
    finally:
        room.close()


def test_a_pass_parses_only_the_batches_it_applies(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, monkeypatch
) -> None:
    ids = [spool.enqueue("ingest", _pocket(f"r{i}", 3)).batch_id for i in range(20)]
    loaded: list[str] = []
    real_load = spool.load

    def spy(name: str):
        loaded.append(name)
        return real_load(name)

    monkeypatch.setattr(spool, "load", spy)
    monkeypatch.setattr(
        spool, "pending", lambda: pytest.fail("a drain pass must not parse the whole inbox")
    )
    fake = {"t": 0.0}
    real = room.ingest_records

    def costly(records, **kw):
        fake["t"] += 0.08
        return real(records, **kw)

    monkeypatch.setattr(room, "ingest_records", costly)
    d = _drain(spool, room, clock, rec, monotonic=lambda: fake["t"])
    report = d.drain_once(0.25)  # three record starts: exactly the head batch
    assert report.batches_done == (ids[0],)
    assert report.budget_exhausted
    assert [n[: -len(".json")] for n in loaded] == [ids[0]]
    # Later passes continue in enqueue order, one batch each.
    for expected in ids[1:4]:
        fake["t"] = 0.0
        assert d.drain_once(0.25).batches_done == (expected,)
    assert [n[: -len(".json")] for n in loaded] == ids[:4]
