"""Part 2 of the ``tests/test_memory_ingest.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from embodiment import continuity
from embodiment import memory as mem
from embodiment.ingest import contract
from tests import _memory_ingest_support
from tests._memory_ingest_support import (
    _batch,
    _recall_ids,
    _stored,
)

_home = _memory_ingest_support._home
room = _memory_ingest_support.room

pytestmark = pytest.mark.skipif(
    not continuity.eidetic_available(), reason="eidetic is not installed"
)


def test_a_closed_layer_refuses_visibly(tmp_path) -> None:
    r = mem.RoomMemory(tmp_path / "s")
    r.close()
    result = r.ingest_records(_batch(("r1", "fact", 1, "late")))
    assert not result.ok
    assert result.degradations[0].code == mem.CODE_CLOSED


def test_the_store_seam_raising_degrades(tmp_path) -> None:
    def boom(*a, **kw):
        raise RuntimeError("secret heard line")

    r = mem.RoomMemory(tmp_path / "s", seams=mem.MemorySeams(remember_fn=boom))
    result = r.ingest_records(_batch(("r1", "fact", 1, "kiwi")))
    r.close()
    assert not result.ok
    assert result.failed
    assert "secret heard line" not in json.dumps(result.to_dict())


def test_ingested_files_are_private_on_disk(room, tmp_path) -> None:
    assert room.ingest_records(_batch(("r1", "fact", 1, "tapir"))).ok
    path = tmp_path / "store" / f"{mem.INGEST_SCOPE}__private.jsonl"
    assert path.stat().st_mode & 0o777 == 0o600


# -- criterion 4: forget by source and by id ------------------------------------------------


def _thirty(room) -> None:
    specs = [
        (f"rec{i // 10}", "fact", i % 10, f"distinct fact {i} about topic{i}") for i in range(30)
    ]
    assert room.ingest_records(_batch(*specs)).ok


def test_forget_source_archives_exactly_one_recording(room) -> None:
    _thirty(room)
    result = room.forget_source("pocket", "rec1")
    assert result.ok
    assert result.matched == 10
    assert len(result.archived) == 10
    rows = _stored(room)
    states = {rid: row["lifecycle"] for rid, row in rows.items()}
    archived = [rid for rid, st in states.items() if st == "archived"]
    assert sorted(archived) == sorted(f"pocket.rec1.fact.{n}" for n in range(10))
    assert sum(1 for st in states.values() if st != "archived") == 20
    assert _recall_ids(room, "distinct")
    assert all("rec1" not in i for i in _recall_ids(room, "distinct"))


def test_forget_source_enumerates_rather_than_ranking(room) -> None:
    # Many records, query-unfriendly text: a ranked top-k recall could not see them all.
    specs = [("big", "fact", i, f"word{i} zzz") for i in range(60)]
    assert room.ingest_records(_batch(*specs[:60])).ok
    # A generous total deadline: this pins enumeration, not speed (d6 made the
    # deadline one total, so a loaded suite could otherwise end it partial).
    result = room.forget_source("pocket", "big", deadline=30.0)
    assert result.matched == 60
    assert len(result.archived) == 60


def test_forget_source_is_idempotent_and_reports_the_already_archived(room) -> None:
    _thirty(room)
    room.forget_source("pocket", "rec0")
    again = room.forget_source("pocket", "rec0")
    assert again.ok
    assert again.archived == ()
    assert len(again.already_archived) == 10


def test_forget_source_never_touches_the_room_scope(room) -> None:
    room.remember("room memory about rec1", record_id="gwen-keep")
    _thirty(room)
    room.forget_source("pocket", "rec1")
    assert _stored(room, "gwen")["gwen-keep"]["lifecycle"] == "active"


class _SlowStore:
    """list_fn + archive_fn seams where every step costs *step* seconds of wall time."""

    def __init__(self, n: int, step: float) -> None:
        self.step = step
        self.rows = {
            f"pocket.slow.fact.{i}": {
                "id": f"pocket.slow.fact.{i}",
                "lifecycle": "active",
                "metadata": {"source": "pocket", "recording_id": "slow"},
            }
            for i in range(n)
        }

    def list_fn(self, **_kw: Any) -> list[dict[str, Any]]:
        time.sleep(self.step)
        return [dict(r) for r in self.rows.values()]

    def archive_fn(self, identifier: str, **_kw: Any) -> Any:
        time.sleep(self.step)
        self.rows[identifier]["lifecycle"] = continuity.LIFECYCLE_ARCHIVED
        return continuity.ArchiveOutcome(ok=True, record_id=identifier, degradation=None)


def test_forget_source_keeps_one_total_deadline_and_resumes(tmp_path) -> None:
    """d6: the deadline bounds the whole forget, not each step (1 + matched steps)."""
    store = _SlowStore(n=40, step=0.03)
    room = mem.RoomMemory(
        tmp_path / "s",
        max_inflight=64,
        seams=mem.MemorySeams(list_fn=store.list_fn, archive_fn=store.archive_fn),
    )
    try:
        started = time.monotonic()
        first = room.forget_source("pocket", "slow", deadline=0.3)
        elapsed = time.monotonic() - started
        assert elapsed < 0.3 + 0.15, f"forget_source ran {elapsed:.2f}s against a 0.3s deadline"
        assert not first.ok
        assert first.matched == 40
        assert 0 < len(first.archived) < 40
        assert first.failed, "the ids it did not reach are reported, so the caller retries"
        reached = set(first.archived) | {rid for rid, _ in first.failed}
        assert reached == set(store.rows)
        codes = {code for _, code in first.failed}
        assert codes <= {mem.CODE_INGEST_NOT_ATTEMPTED, mem.CODE_REMEMBER_DEFERRED}
        time.sleep(0.1)  # let a step deferred past the deadline land
        again = room.forget_source("pocket", "slow", deadline=10.0)
        assert again.ok
        assert again.matched == 40
        assert len(again.archived) + len(again.already_archived) == 40
        assert all(r["lifecycle"] == "archived" for r in store.rows.values())
    finally:
        room.close()


def test_forget_source_with_room_left_is_unchanged(tmp_path) -> None:
    store = _SlowStore(n=5, step=0.0)
    room = mem.RoomMemory(
        tmp_path / "s",
        seams=mem.MemorySeams(list_fn=store.list_fn, archive_fn=store.archive_fn),
    )
    try:
        result = room.forget_source("pocket", "slow", deadline=5.0)
    finally:
        room.close()
    assert result.ok
    assert len(result.archived) == 5
    assert result.failed == ()


def test_forget_source_matches_the_issue_key_for_newspaper(room) -> None:
    lines = [
        json.dumps(
            {
                "id": f"newspaper:2026-10-01:item:{n}",
                "type": "item",
                "text": f"headline number {n}",
                "metadata": {
                    "source": "newspaper",
                    "issue_date": issue,
                    "section": "s",
                    "url": "https://example.invalid/x",
                },
            }
        )
        for n, issue in ((1, "2026-10-01"), (2, "2026-10-01"), (3, "2026-10-02"))
    ]
    batch = contract.validate_batch(lines)
    assert isinstance(batch, contract.Batch)
    assert room.ingest_records(batch.records).ok
    result = room.forget_source("newspaper", "2026-10-01")
    assert len(result.archived) == 2


def test_forget_source_rejects_an_unregistered_source(room) -> None:
    _thirty(room)
    for bad in (("diary", "rec1"), ("pocket", ""), (None, "rec1"), ("pocket", None)):
        result = room.forget_source(*bad)  # type: ignore[arg-type]
        assert not result.ok
        assert result.degradations
    assert all(r["lifecycle"] != "archived" for r in _stored(room).values())


def test_forget_ids_archives_exact_ids_only(room) -> None:
    _thirty(room)
    result = room.forget_ids(["pocket.rec0.fact.3", "pocket.rec0.fact.4", "pocket.nope.fact.1"])
    assert result.archived == ("pocket.rec0.fact.3", "pocket.rec0.fact.4")
    assert result.not_found == ("pocket.nope.fact.1",)
    assert sum(1 for r in _stored(room).values() if r["lifecycle"] == "archived") == 2


def test_forget_ids_cannot_reach_another_scope(room) -> None:
    room.remember("room memory", record_id="gwen-keep")
    result = room.forget_ids(["gwen-keep"])
    assert result.not_found == ("gwen-keep",)
    assert result.archived == ()
    assert _stored(room, "gwen")["gwen-keep"]["lifecycle"] == "active"


def test_forget_ids_flags_unusable_ids(room) -> None:
    result = room.forget_ids(["bad id!", 7])
    assert not result.ok
    assert len(result.failed) == 2


def test_forget_never_raises_on_a_broken_list_seam(tmp_path) -> None:
    def boom(**kw):
        raise OSError("disk gone")

    r = mem.RoomMemory(tmp_path / "s", seams=mem.MemorySeams(list_fn=boom))
    result = r.forget_source("pocket", "rec1")
    r.close()
    assert not result.ok
    assert result.degradations


# -- criterion 5b: the forget tool's id path cannot reach the ingest scope --------------------


def test_the_forget_tool_path_cannot_archive_an_ingest_record(room) -> None:
    assert room.ingest_records(_batch(("r1", "fact", 1, "ocelot fact"))).ok
    result = room.forget("pocket.r1.fact.1")
    assert not result.ok
    assert _stored(room)["pocket.r1.fact.1"]["lifecycle"] == "active"


def test_a_room_pinned_to_the_ingest_scope_refuses_the_forget_tool(tmp_path) -> None:
    r = mem.RoomMemory(tmp_path / "s", scope=mem.INGEST_SCOPE)
    assert r.ingest_records(_batch(("r1", "fact", 1, "ibex fact"))).ok
    result = r.forget("pocket.r1.fact.1")
    r.close()
    assert not result.ok
    assert result.code == continuity.CODE_INVALID_RECORD
    assert _stored(r)["pocket.r1.fact.1"]["lifecycle"] == "active"


# -- review of PR #98 (2026-10-24): an abandoned to-dos listing is never stacked -------


class _HeldLister:
    """A list seam that blocks until released and counts its enumerations."""

    def __init__(self) -> None:
        self.calls = 0
        self.release = threading.Event()

    def __call__(self, **kw: Any) -> list[dict[str, Any]]:
        self.calls += 1
        self.release.wait(5.0)
        return [
            {"id": "pocket.r1.action.0", "type": "action_item", "text": "water the ferns"},
            {"id": "pocket.r1.fact.0", "type": "fact", "text": "the ferns are green"},
        ]


def test_a_listing_still_running_is_joined_not_started_again(tmp_path) -> None:
    """/api/todos bounds list_ingest at 3 s, but an abandoned enumeration keeps running
    and holding the store lock; each page load used to start another one beside it."""
    lister = _HeldLister()
    r = mem.RoomMemory(
        tmp_path / "s", ingest_scope=mem.INGEST_SCOPE, seams=mem.MemorySeams(list_fn=lister)
    )
    try:
        first = r.list_ingest(record_type="action_item", deadline=0.05)
        assert not first.ok
        assert first.degradations
        second = r.list_ingest(record_type="action_item", deadline=0.05)
        assert not second.ok
        assert second.degradations
        assert lister.calls == 1, "a second enumeration ran beside the abandoned one"

        joined: list[Any] = []
        waiter = threading.Thread(
            target=lambda: joined.append(r.list_ingest(record_type="action_item", deadline=5.0))
        )
        waiter.start()
        time.sleep(0.05)
        lister.release.set()
        waiter.join(5.0)
        assert joined
        assert joined[0].ok
        assert [x["id"] for x in joined[0].records] == ["pocket.r1.action.0"]
        assert lister.calls == 1, "the joiner got the running listing's result"

        fresh = r.list_ingest(record_type=None, deadline=5.0)
        assert fresh.ok
        assert len(fresh.records) == 2
        assert lister.calls == 2, "a finished listing is not cached: the next load re-reads"
    finally:
        lister.release.set()
        r.close()
