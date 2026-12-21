"""RoomMemory's ingest write side: two scopes, supersede flip, forget by source.

Synthetic data only. Every test uses a tmp store dir and the real eidetic
backend, so the assertions are about what is on disk, not about a mock.
"""

from __future__ import annotations

import threading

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


def test_constants_match_the_contract() -> None:
    assert mem.INGEST_SCOPE == contract.INGEST_SCOPE
    assert mem.INGEST_VISIBILITY == contract.INGEST_VISIBILITY
    for source, key in mem._SOURCE_ID_KEYS.items():
        assert key in contract.REGISTRY[source].required


# -- criterion 2: recall reads exactly two scopes --------------------------------------


def test_recall_reads_the_room_scope_and_the_ingest_scope_only(room, tmp_path) -> None:
    room.remember("zebrafish note from the room", record_id="gwen-1")
    assert room.ingest_records(_batch(("r1", "fact", 1, "zebrafish fact from a recording"))).ok
    other = mem.RoomMemory(tmp_path / "store", scope="some-other-scope")
    other.remember("zebrafish note from a stranger", record_id="other-1")
    other.close()
    ids = _recall_ids(room, "zebrafish")
    assert sorted(ids) == ["gwen-1", "pocket.r1.fact.1"]


def test_a_room_without_an_ingest_scope_does_not_read_it(tmp_path) -> None:
    writer = mem.RoomMemory(tmp_path / "store", scope="gwen", ingest_scope=mem.INGEST_SCOPE)
    assert writer.ingest_records(_batch(("r1", "fact", 1, "okapi fact"))).ok
    writer.close()
    plain = mem.RoomMemory(tmp_path / "store")
    assert _recall_ids(plain, "okapi") == []
    plain.close()


def test_both_scopes_are_read_inside_one_deadline(tmp_path) -> None:
    calls: list[str] = []
    gate = threading.Event()

    def slow_recall(query, **kw):
        calls.append(kw["scope"])
        gate.wait(timeout=5)
        return continuity.RecallOutcome(ok=True, records=[], degradation=None)

    r = mem.RoomMemory(
        tmp_path / "s", ingest_scope=mem.INGEST_SCOPE, seams=mem.MemorySeams(recall_fn=slow_recall)
    )
    result = r.recall("x", deadline=0.05, mode="keyword")
    assert not result.ok
    assert result.degradations[0].code == mem.CODE_DEADLINE_EXCEEDED
    gate.set()
    r.close()


def test_recall_asks_exactly_the_two_scopes(tmp_path) -> None:
    seen: list[tuple[str, str]] = []

    def spy(query, **kw):
        seen.append((kw["scope"], kw["visibility"]))
        return continuity.RecallOutcome(ok=True, records=[], degradation=None)

    r = mem.RoomMemory(
        tmp_path / "s",
        scope="gwen",
        ingest_scope=mem.INGEST_SCOPE,
        seams=mem.MemorySeams(recall_fn=spy),
    )
    r.recall("x", deadline=5.0, mode="keyword")
    r.close()
    assert seen == [("gwen", "private"), (mem.INGEST_SCOPE, "private")]


def test_a_failing_ingest_read_costs_only_the_ingest_hits(tmp_path) -> None:
    def fn(query, **kw):
        if kw["scope"] == mem.INGEST_SCOPE:
            raise RuntimeError("boom")
        return continuity.RecallOutcome(
            ok=True, records=[{"id": "g", "text": "t"}], degradation=None
        )

    r = mem.RoomMemory(
        tmp_path / "s", ingest_scope=mem.INGEST_SCOPE, seams=mem.MemorySeams(recall_fn=fn)
    )
    result = r.recall("x", deadline=5.0, mode="keyword")
    r.close()
    assert [x["id"] for x in result.records] == ["g"]
    assert any(d.stage == "recall" for d in result.degradations)


# -- criterion 3: writes and the supersede flip -----------------------------------------


def test_ingest_writes_private_into_the_ingest_scope(room, tmp_path) -> None:
    result = room.ingest_records(_batch(("r1", "fact", 1, "narwhal fact")))
    assert result.ok
    assert result.written == ("pocket.r1.fact.1",)
    rows = _stored(room)
    row = rows["pocket.r1.fact.1"]
    assert row["scope"] == {"name": mem.INGEST_SCOPE, "visibility": "private"}
    assert row["metadata"]["wire_id"] == "pocket:r1:fact:1"
    assert not (tmp_path / "store" / "gwen__private.jsonl").exists()


def test_scope_is_not_taken_from_the_record(room) -> None:
    rec = _batch(("r1", "fact", 1, "pangolin fact"))[0]
    rec["scope"] = "gwen"
    rec["visibility"] = "public"
    assert room.ingest_records([rec]).ok
    assert "pocket.r1.fact.1" in _stored(room)
    assert _stored(room, "gwen") == {}


def test_one_record_is_one_executor_job(tmp_path) -> None:
    holds: list[int] = []
    r = mem.RoomMemory(tmp_path / "s")
    original = r._submit

    def counting(work, *, record_id=None):
        holds.append(1)
        return original(work, record_id=record_id)

    r._submit = counting  # type: ignore[method-assign]
    result = r.ingest_records(
        _batch(
            ("r1", "fact", 1, "alpha one"),
            ("r1", "fact", 2, "alpha two"),
            ("r1", "fact", 3, "alpha three"),
        )
    )
    r.close()
    assert result.ok
    assert len(result.written) == 3
    assert len(holds) == 3


def test_a_supersede_flips_the_old_record_before_returning(room) -> None:
    assert room.ingest_records(_batch(("r1", "fact", 1, "quokka lives in the old place"))).ok
    result = room.ingest_records(
        _batch(("r1", "fact", 2, "quokka lives in the new place", "pocket:r1:fact:1"))
    )
    assert result.ok
    assert result.superseded == ("pocket.r1.fact.1",)
    assert _stored(room)["pocket.r1.fact.1"]["lifecycle"] != "active"
    assert _recall_ids(room, "quokka") == ["pocket.r1.fact.2"]


def test_superseding_an_unknown_record_is_not_a_failure(room) -> None:
    result = room.ingest_records(_batch(("r1", "fact", 2, "gecko fact", "pocket:r1:fact:1")))
    assert result.ok
    assert result.superseded == ()
    assert _stored(room)["pocket.r1.fact.2"]["supersedes"] == "pocket.r1.fact.1"


def test_a_failed_supersede_flip_is_reported_not_swallowed(tmp_path) -> None:
    def broken_archive(*a, **kw):
        return continuity.ArchiveOutcome(
            ok=False,
            record_id="x",
            degradation=continuity.Degradation("eidetic", "archive", "subsystem-error", "no"),
        )

    r = mem.RoomMemory(tmp_path / "s", seams=mem.MemorySeams(archive_fn=broken_archive))
    assert r.ingest_records(_batch(("r1", "fact", 1, "lemur old"))).ok
    result = r.ingest_records(_batch(("r1", "fact", 2, "lemur new", "pocket:r1:fact:1")))
    r.close()
    assert not result.ok
    assert result.failed
    assert result.degradations


# -- criterion 5: collapse ---------------------------------------------------------------


def test_a_hash_collision_is_reported_and_nothing_is_deleted(room) -> None:
    assert room.ingest_records(_batch(("r1", "fact", 1, "identical words"))).ok
    result = room.ingest_records(_batch(("r2", "fact", 1, "identical words")))
    assert result.collapsed == (("pocket.r2.fact.1", "pocket.r1.fact.1"),)
    assert result.written == ()
    assert any(d.code == mem.CODE_INGEST_COLLAPSED for d in result.degradations)
    assert set(_stored(room)) == {"pocket.r1.fact.1"}


def test_a_collision_inside_one_batch_is_reported(room) -> None:
    result = room.ingest_records(
        _batch(("r1", "fact", 1, "twin text"), ("r2", "fact", 1, "twin text"))
    )
    assert result.written == ("pocket.r1.fact.1",)
    assert result.collapsed == (("pocket.r2.fact.1", "pocket.r1.fact.1"),)


def test_a_collision_with_the_superseded_record_replaces_it_and_says_so(room) -> None:
    assert room.ingest_records(_batch(("r1", "fact", 1, "same sentence"))).ok
    result = room.ingest_records(_batch(("r1", "fact", 2, "same sentence", "pocket:r1:fact:1")))
    assert result.ok
    assert result.written == ("pocket.r1.fact.2",)
    assert result.collapsed == (("pocket.r1.fact.2", "pocket.r1.fact.1"),)
    assert set(_stored(room)) == {"pocket.r1.fact.2"}


def test_re_ingesting_the_same_id_is_idempotent_not_a_collapse(room) -> None:
    batch = _batch(("r1", "fact", 1, "same again"))
    assert room.ingest_records(batch).ok
    again = room.ingest_records(batch)
    assert again.ok
    assert again.collapsed == ()
    assert len(_stored(room)) == 1


# -- bad input, saturation, degrade-never-raise --------------------------------------------


def test_unusable_records_are_failed_not_raised(room) -> None:
    result = room.ingest_records([{"id": "x y", "text": "t", "type": "fact"}, "nope", None])
    assert not result.ok
    assert len(result.failed) == 3
    assert result.degradations


def test_a_saturated_layer_stops_the_batch_and_names_the_rest(tmp_path) -> None:
    r = mem.RoomMemory(tmp_path / "s", max_inflight=1)
    r._inflight = 1  # every slot taken
    result = r.ingest_records(_batch(("r1", "fact", 1, "a one"), ("r1", "fact", 2, "a two")))
    r._inflight = 0
    r.close()
    assert not result.ok
    assert result.written == ()
    assert result.not_attempted == ("pocket.r1.fact.2",)
    assert any(d.code == mem.CODE_SATURATED for d in result.degradations)
