"""The drain: the daemon's single writer for the ingest spool, plus newspaper retention.

Synthetic data only. Every test uses a tmp spool and a real RoomMemory over a tmp
store dir with the real eidetic files backend, so the assertions are about what
is on disk, not about a mock. Wall time and the pass budget are both injected.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from embodiment import continuity
from embodiment import memory as mem
from embodiment.daemon import drain as dr
from embodiment.ingest.spool import Spool
from tests import _daemon_drain_support as _support
from tests._daemon_drain_support import (  # noqa: F401  (re-exported for other tests)
    _STORE_OWNED,
    DAY,
    ISSUE,
    ISSUE_EPOCH,
    Clock,
    Recorder,
    _drain,
    _Killed,
    _lifecycle,
    _newspaper,
    _normalised,
    _pocket,
    _recall_ids,
    _scope_file,
    _stored,
    pytestmark,
)

_home = _support._home
clock = _support.clock
rec = _support.rec
room = _support.room
spool = _support.spool


# ── budget ───────────────────────────────────────────────────────────────


def test_budget_is_half_the_heartbeat() -> None:
    assert dr.budget_for(0.5) == pytest.approx(0.25)
    assert dr.budget_for("nonsense") == pytest.approx(0.25)
    assert dr.budget_for(-1) == 0.0


def test_codes_are_app_ingest() -> None:
    assert len(set(dr.CODES)) == len(dr.CODES)
    assert all(code.startswith("app-ingest-") for code in dr.CODES)


# ── criterion 2: order, done/ exactly once, one record per lock hold ────


def test_batches_apply_in_enqueue_order_and_move_to_done_exactly_once(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder
) -> None:
    assert spool.enqueue("ingest", _pocket("r1", 3)).ok
    # A forget queued after the ingest must land after it: if it overtook, r1 stays active.
    assert spool.enqueue("forget", [{"source": "pocket", "source_id": "r1"}]).ok
    assert spool.enqueue("ingest", _pocket("r2", 2)).ok
    assert spool.enqueue("forget", [{"id": "pocket:r2:fact:1"}]).ok
    d = _drain(spool, room, clock, rec)

    report = d.drain_once(5.0)

    assert len(report.batches_done) == 4
    assert not report.batches_failed
    life = _lifecycle(room)
    assert all(life[f"pocket.r1.fact.{i}"] == "archived" for i in range(3))
    assert life["pocket.r2.fact.0"] == "active"
    assert life["pocket.r2.fact.1"] == "archived"
    s = spool.status()
    assert (s.pending, s.done, s.failed) == (0, 4, 0)
    receipts = sorted(p.name for p in spool.done_dir.iterdir())
    assert receipts == sorted(f"{b}.json" for b in report.batches_done)
    # Receipts only: no record text survives in done/.
    assert not any("otters" in p.read_text("utf-8") for p in spool.done_dir.iterdir())

    again = d.drain_once(5.0)
    assert again.batches_done == ()
    assert again.records_applied == 0
    assert spool.status().done == 4
    assert rec.calls == []


def test_each_record_is_its_own_store_job(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, monkeypatch
) -> None:
    sizes: list[int] = []
    real = room.ingest_records

    def spy(records, **kw):
        records = list(records)
        sizes.append(len(records))
        return real(records, **kw)

    monkeypatch.setattr(room, "ingest_records", spy)
    held: list[bool] = []
    real_list = room._list_fn

    def list_spy(**kw):
        # _STORE_LOCK is an RLock held by the worker for exactly this one record.
        held.append(continuity._STORE_LOCK._is_owned())
        return real_list(**kw)

    monkeypatch.setattr(room, "_list_fn", list_spy)
    assert spool.enqueue("ingest", _pocket("r1", 5)).ok
    _drain(spool, room, clock, rec).drain_once(5.0)
    assert sizes == [1, 1, 1, 1, 1]
    assert held == [True] * 5
    assert not continuity._STORE_LOCK._is_owned()


def test_a_recall_mid_drain_meets_its_deadline(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, monkeypatch
) -> None:
    """The drain yields the store lock between records, so a turn's recall gets in."""
    gate = threading.Event()
    real = room.ingest_records
    seen: list[float] = []

    def slow(records, **kw):
        out = real(records, **kw)
        gate.set()
        time.sleep(0.02)  # between records: the lock is free here
        return out

    monkeypatch.setattr(room, "ingest_records", slow)
    assert spool.enqueue("ingest", _pocket("r1", 10)).ok
    d = _drain(spool, room, clock, rec)
    worker = threading.Thread(target=d.drain_once, args=(5.0,))
    worker.start()
    assert gate.wait(5.0)
    t0 = time.monotonic()
    result = room.recall("otters", deadline=mem.DEFAULT_DEADLINE, mode="keyword")
    seen.append(time.monotonic() - t0)
    worker.join(5.0)
    assert result.ok
    assert result.degradations == ()
    assert seen[0] < mem.DEFAULT_DEADLINE


def test_killed_between_records_rerun_completes_idempotently(
    tmp_path: Path, spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, monkeypatch
) -> None:
    records = _pocket("r1", 6)
    # The reference: the same batch drained cleanly once into a separate store.
    ref_room = mem.RoomMemory(tmp_path / "ref", scope="gwen", ingest_scope=mem.INGEST_SCOPE)
    ref_spool = Spool(tmp_path / "ref-spool")
    assert ref_spool.enqueue("ingest", records).ok
    assert dr.Drain(ref_spool, ref_room, clock=clock).drain_once(5.0).batches_done
    reference = _normalised(ref_room)
    ref_room.close()

    assert spool.enqueue("ingest", records).ok
    real = room.ingest_records
    calls = {"n": 0}

    def dies_after_three(batch, **kw):
        calls["n"] += 1
        if calls["n"] == 4:
            raise _Killed()
        return real(batch, **kw)

    monkeypatch.setattr(room, "ingest_records", dies_after_three)
    drain = _drain(spool, room, clock, rec)
    with pytest.raises(_Killed):
        drain.drain_once(5.0)
    assert len(_stored(room)) == 3
    assert spool.status().pending == 1
    assert spool.status().done == 0

    monkeypatch.setattr(room, "ingest_records", real)
    restarted = _drain(spool, room, clock, rec)  # a new process: no cursor survives
    report = restarted.drain_once(5.0)
    assert len(report.batches_done) == 1
    assert report.records_applied == 6  # the whole batch re-applied, from record 0
    s = spool.status()
    assert (s.pending, s.done, s.failed) == (0, 1, 0)
    assert _normalised(room) == reference
    assert rec.calls == []


def test_a_batch_bigger_than_the_budget_carries_its_cursor(
    spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, monkeypatch
) -> None:
    fake = {"t": 0.0}
    real = room.ingest_records
    calls: list[str] = []

    def costly(records, **kw):
        records = list(records)
        calls.append(records[0]["id"])
        fake["t"] += 0.08  # each record costs 0.08 s of the pass budget
        return real(records, **kw)

    monkeypatch.setattr(room, "ingest_records", costly)
    assert spool.enqueue("ingest", _pocket("r1", 7)).ok
    d = _drain(spool, room, clock, rec, monotonic=lambda: fake["t"])

    passes = []
    for _ in range(10):
        report = d.drain_once(0.25)
        passes.append(report.records_applied)
        if report.batches_done:
            break
    # 0.25 s fits three starts (0.25, 0.17, 0.09 remaining; 0.01 is too little).
    assert passes == [3, 3, 1]
    assert len(calls) == 7
    assert len(set(calls)) == 7  # nothing re-applied across passes
    assert spool.status().done == 1
    assert rec.calls == []


def test_a_hung_store_never_holds_a_pass_past_its_budget(
    tmp_path: Path, spool: Spool, clock: Clock, rec: Recorder
) -> None:
    release = threading.Event()

    def hung_remember(record, **kw):
        release.wait(10.0)
        return continuity.remember(record, **kw)

    room = mem.RoomMemory(
        tmp_path / "store",
        scope="gwen",
        ingest_scope=mem.INGEST_SCOPE,
        seams=mem.MemorySeams(remember_fn=hung_remember),
    )
    try:
        assert spool.enqueue("ingest", _pocket("r1", 3)).ok
        d = _drain(spool, room, clock, rec)
        t0 = time.monotonic()
        report = d.drain_once(0.2)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.2 + 0.1
        assert report.stalled
        assert not report.batches_done
        assert rec.codes() == [dr.APP_INGEST_RECORD_DEFERRED]
        assert spool.status().pending == 1
        assert d.status()["stalled"] is True

        # Inside the backoff the head is not retried at all.
        clock.advance(1.0)
        assert d.drain_once(0.2).stalled
        assert rec.codes() == [dr.APP_INGEST_RECORD_DEFERRED]

        release.set()
        deadline = time.monotonic() + 5.0
        while room.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        clock.advance(dr.MAX_RETRY_BACKOFF_S)
        report = d.drain_once(5.0)
        assert len(report.batches_done) == 1
        assert len(_stored(room)) == 3
        assert d.status()["stalled"] is False
    finally:
        release.set()
        room.close()


def test_a_transient_failure_is_recorded_once_and_backs_off(
    tmp_path: Path, spool: Spool, clock: Clock, rec: Recorder
) -> None:
    broken = {"on": True}

    def flaky(record, **kw):
        if broken["on"]:
            raise OSError("synthetic disk fault")
        return continuity.remember(record, **kw)

    room = mem.RoomMemory(
        tmp_path / "store",
        scope="gwen",
        ingest_scope=mem.INGEST_SCOPE,
        seams=mem.MemorySeams(remember_fn=flaky),
    )
    try:
        assert spool.enqueue("ingest", _pocket("r1", 2)).ok
        assert spool.enqueue("ingest", _pocket("r2", 2)).ok
        d = _drain(spool, room, clock, rec)
        retries = []
        for _ in range(5):
            assert d.drain_once(1.0).stalled
            retries.append(d.status()["retry_at"] - clock())
            clock.advance(d.status()["retry_at"] - clock())
        assert rec.codes() == [dr.APP_INGEST_RECORD_FAILED]
        assert "synthetic disk fault" not in rec.calls[0][1]
        assert retries == [2.0, 4.0, 8.0, 16.0, 32.0]
        # Order holds: nothing of the second batch was written while the head stalled.
        assert _stored(room) == {}
        assert spool.status().pending == 2
        assert spool.status().failed == 0

        broken["on"] = False
        report = d.drain_once(5.0)
        assert len(report.batches_done) == 2
        assert d.status()["stalled"] is False
    finally:
        room.close()
