"""Gwen remembers recordings: one writer, forget (split from ``test_acceptance_ingest.py``)."""

from __future__ import annotations

import json
import time

from embodiment import memory as mem
from embodiment import vectors
from tests import _acceptance_ingest_support as _support
from tests._acceptance_ingest_support import (
    OTTER,
    POCKET_SENTINEL,
    Rig,
    bag_vector,
    pocket,
)

rig = _support.rig
pytestmark = _support.pytestmark


# ── clauses 4 and 5: one verb, one writer ─────────────────────────────────────


class TestOneVerbOneWriter:
    def test_the_verb_runs_under_the_producers_runner_and_is_idempotent(self, rig: Rig) -> None:
        # rig.cli() IS the producer's runner: env {PATH, LANG}, stdin closed, a
        # throwaway cwd, absolute --file / --state-dir, exit 0 asserted inside.
        batch = [pocket(1, OTTER), pocket(2)]
        first = rig.ingest(batch, "same-file")
        assert first  # a JSON result, not a traceback
        rig.drain_intervals_until(lambda: rig.pending() == 0)
        scope_files = sorted(
            p for p in rig.store_dir.rglob("*") if p.is_file() and mem.INGEST_SCOPE in str(p)
        )
        snapshot = {p: p.read_bytes() for p in scope_files}
        assert len(rig.store_records(mem.INGEST_SCOPE)) == 2

        rig.ingest(batch, "same-file")  # the engine retried the step
        rig.drain_intervals_until(lambda: rig.pending() == 0)

        assert len(rig.store_records(mem.INGEST_SCOPE)) == 2, "re-enqueue duplicated records"
        assert {p: p.read_bytes() for p in scope_files} == snapshot, "the store changed"

    def test_the_verb_never_writes_the_store_only_the_running_daemon_does(self, rig: Rig) -> None:
        rig.ingest([pocket(1, OTTER)], "pocket-batch")

        inbox_files = sorted((rig.state_dir / "ingest" / "inbox").glob("*.json"))
        assert len(inbox_files) == 1, "the verb enqueued one batch into the daemon's inbox"
        assert rig.store_records(mem.INGEST_SCOPE) == []
        assert not [p for p in rig.store_dir.rglob("*") if p.is_file()], "the verb wrote the store"
        modes = {p: p.stat().st_mode & 0o777 for p in inbox_files}
        assert set(modes.values()) == {0o600}
        assert {p.parent.stat().st_mode & 0o777 for p in inbox_files} == {0o700}

        rig.drain_intervals_until(lambda: rig.pending() == 0)
        assert len(rig.store_records(mem.INGEST_SCOPE)) == 1
        assert list((rig.state_dir / "ingest" / "inbox").glob("*.json")) == []
        # Only the drain worker (one thread) ever writes the ingest scope: the
        # daemon's own remember tool writes the gwen scope and nothing else.
        assert rig.app.status()["ingest"]["worker"]["failures"] == 0


# ── criterion 3: nothing lost ─────────────────────────────────────────────────


class TestNothingLoses:
    def test_100_interleaved_ingest_and_remember_writes_lose_no_record(self, rig: Rig) -> None:
        per_batch, batches = 20, 5  # 100 ingested records
        for b in range(batches):
            records = [pocket(b * per_batch + k) for k in range(per_batch)]
            rig.ingest(records, f"interleave-{b}")
            for k in range(per_batch):  # 100 remember writes, interleaved with the drain
                n = b * per_batch + k
                assert rig.app._remember_tool(fact=f"synthetic remembered note {n}").startswith(
                    "ok"
                )
            rig.app.pump()

        deadline = time.monotonic() + 60.0
        while rig.pending() and time.monotonic() < deadline:
            rig.app.pump()
            time.sleep(0.02)
        assert rig.pending() == 0

        ingested = rig.store_records(mem.INGEST_SCOPE)
        notes = [r for r in rig.store_records("gwen") if "synthetic remembered note" in r["text"]]
        assert len(ingested) == per_batch * batches == 100
        assert len(notes) == per_batch * batches == 100
        assert {r["text"] for r in notes} == {f"synthetic remembered note {n}" for n in range(100)}
        assert {r["metadata"]["recording_id"] for r in ingested} == {
            f"synrec{n}" for n in range(100)
        }
        failed = [p for p in (rig.state_dir / "inbox").rglob("*") if "failed" in str(p)]
        assert [p for p in failed if p.is_file()] == []


# ── criterion 4 / h46: forget leaves no second copy ───────────────────────────


class TestForgetLeavesNoCopy:
    """After ingest then forget of a recording, only the archived store record keeps its text.

    Scope note: a conversation that quoted a fact is the conversation's own
    transcript, not the spool's copy; the turn here asks only about the surviving
    recording, so the scan can be strict.
    """

    def test_no_file_but_the_archived_store_record_holds_the_forgotten_text_or_vector(
        self, rig: Rig
    ) -> None:
        gone_text = f"synthetic gone fact {POCKET_SENTINEL}-gone about badgers"
        kept_text = f"synthetic second fact {POCKET_SENTINEL}-kept about badgers"
        second_fact_of_recording_7 = pocket(7, kept_text)
        second_fact_of_recording_7["id"] = "pocket:synrec7:fact:70"
        rig.ingest(
            [
                pocket(7, gone_text),
                second_fact_of_recording_7,
            ],
            "doomed",
        )
        rig.ingest([pocket(9, f"synthetic other fact {POCKET_SENTINEL}-other about swans")], "kept")
        rig.drain_intervals_until(lambda: rig.pending() == 0)
        other_text = f"synthetic other fact {POCKET_SENTINEL}-other about swans"
        rig.wait_vectors(gone_text, kept_text, other_text)
        # Sanity: before the forget, the sentinel is in the store AND its vector is cached.
        assert any(gone_text == r["text"] for r in rig.store_records(mem.INGEST_SCOPE))
        assert rig.cache.get(other_text) is not None
        gone_vector = bag_vector(gone_text)
        assert rig.cache.get(gone_text) == gone_vector

        # A turn about the surviving recording only (so no transcript quotes the doomed one).
        answer = rig.app.controls().chat("other swans")
        assert answer["ok"] is True

        rig.forget("pocket", "synrec7")
        rig.drain_intervals_until(lambda: rig.pending() == 0)
        rig.app.close(deadline=3.0)

        # 1. The store: both of recording 7's records are archived (hidden), the other lives.
        everything = rig.store_records(mem.INGEST_SCOPE)
        archived = {r["text"] for r in everything if r.get("lifecycle") == "archived"}
        live = {r["text"] for r in everything if r.get("lifecycle") != "archived"}
        assert archived == {gone_text, kept_text}
        assert len(live) == 1
        assert f"{POCKET_SENTINEL}-other" in next(iter(live))

        # 2. The vector cache dropped the forgotten entries and kept the survivor's.
        fresh = mem.vector_cache_for(rig.cache_dir)
        assert fresh.get(gone_text) is None
        assert fresh.get(kept_text) is None
        cache_blob = (rig.cache_dir / vectors.CACHE_FILENAME).read_text(encoding="utf-8")
        entries = json.loads(cache_blob)["entries"]
        assert all("synrec7" not in str(e.get("record_id")) for e in entries.values())
        assert gone_vector not in [e["vec"] for e in entries.values()]
        assert any("synrec9" in str(e.get("record_id")) for e in entries.values())
        assert (rig.cache_dir / vectors.CACHE_FILENAME).stat().st_mode & 0o777 == 0o600

        # 3. Grep the whole state dir: the sentinel survives only in the store's archived record.
        needle = f"{POCKET_SENTINEL}-gone".encode()
        holders = [p for p in rig.state_dir.rglob("*") if p.is_file() and needle in p.read_bytes()]
        outside_store = [p for p in holders if rig.store_dir not in p.parents]
        assert outside_store == [], f"a second copy of forgotten text: {outside_store}"
        for p in holders:
            assert rig.store_dir in p.parents
            assert b"archived" in p.read_bytes(), f"{p} holds the text but is not archived"
        # The spool never held a second copy of ANY memory text, forgotten or not.
        spooled = [p for p in (rig.state_dir / "ingest").rglob("*") if p.is_file()]
        assert spooled, "expected done/ receipts"
        for p in spooled:
            assert POCKET_SENTINEL.encode() not in p.read_bytes(), f"{p} keeps memory text"
