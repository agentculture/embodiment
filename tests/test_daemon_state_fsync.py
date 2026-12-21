"""Part of the tests in ``test_daemon_state.py``: fsync and torn lines."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import embodiment.daemon.state as state_mod
import embodiment.daemon.state.jsonl as state_jsonl
from embodiment.daemon.state import (
    LEDGER_FSYNC_PER_APPEND,
    OPERATIONAL_LOG_FSYNC_PER_APPEND,
    TRANSCRIPT_LOG_FSYNC_PER_APPEND,
    DegradationLedger,
    OperationalLog,
    TranscriptLog,
    _last_byte_is_newline_or_empty,
)
from tests import _daemon_state_support as _support

_clean_state_env = _support._clean_state_env


# ── round 4, fix 1: append below the bound, rewrite (+ low-water trim) only ─
#    when crossing it


class TestAppendBelowBoundRewriteOnlyWhenCrossing:
    def test_low_water_ratio_is_named_and_between_zero_and_one(self) -> None:
        assert state_mod._LOW_WATER_RATIO == 0.75
        assert 0 < state_mod._LOW_WATER_RATIO < 1

    def test_operational_log_size_never_exceeds_bound_across_a_few_thousand_writes(
        self, tmp_path
    ) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=20_000)
        for i in range(3_000):
            log.write("heartbeat", step=i, note="roughly a ninety byte event payload, more or less")
            assert log.path.stat().st_size <= 20_000

    def test_transcript_log_size_never_exceeds_bound_across_a_few_thousand_writes(
        self, tmp_path
    ) -> None:
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=20_000)
        for i in range(3_000):
            transcript.write("user", f"turn {i} of a long rambling spoken conversation transcript")
            assert transcript.path.stat().st_size <= 20_000

    def test_a_crossing_rewrite_trims_to_the_low_water_mark_not_to_the_bound(
        self, tmp_path, monkeypatch
    ) -> None:
        """The file's FINAL size after N writes can legitimately sit anywhere
        between the low-water mark and the bound (appends resume and grow it
        again after a trim) — what must hold is that EACH rewrite, at the
        moment it happens, trims down to the low-water mark rather than to
        just-under-the-bound. Captured via a spy on the rewrite helper."""
        sizes_after_rewrite: list[int] = []
        real_rewrite = state_mod._bounded_rewrite_append

        def spy(path, *args, **kwargs):
            result = real_rewrite(path, *args, **kwargs)
            sizes_after_rewrite.append(Path(path).stat().st_size)
            return result

        monkeypatch.setattr(state_jsonl, "_bounded_rewrite_append", spy)

        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=2_000)
        for i in range(200):
            log.write("heartbeat", step=i)

        assert sizes_after_rewrite, "expected at least one rewrite over 200 writes at this bound"
        low_water_bytes = int(2_000 * state_mod._LOW_WATER_RATIO)
        assert all(size <= low_water_bytes for size in sizes_after_rewrite)

    def test_records_stay_readable_and_in_order_after_many_crossings(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=5_000)
        for i in range(1_000):
            log.write("heartbeat", step=i)
        records = log.read_all()
        assert records
        assert records[-1]["step"] == 999
        assert log.path.stat().st_size <= 5_000


# ── round 4, fix 2: fsync policy is a named, per-log-type choice ───────────


class TestFsyncPolicyIsNamedPerLogType:
    def test_ledger_fsync_policy_is_true(self) -> None:
        assert LEDGER_FSYNC_PER_APPEND is True

    def test_operational_log_fsync_policy_is_false(self) -> None:
        assert OPERATIONAL_LOG_FSYNC_PER_APPEND is False

    def test_transcript_log_fsync_policy_is_false(self) -> None:
        assert TRANSCRIPT_LOG_FSYNC_PER_APPEND is False

    def test_operational_log_and_transcript_log_instances_expose_the_policy(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=10_000)
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=10_000)
        assert log.fsync is False
        assert transcript.fsync is False

    def test_ledger_append_calls_fsync_every_time(self, tmp_path, monkeypatch) -> None:
        calls = {"n": 0}
        real_fsync = os.fsync

        def counting_fsync(fd):
            calls["n"] += 1
            return real_fsync(fd)

        monkeypatch.setattr(os, "fsync", counting_fsync)
        ledger = DegradationLedger(tmp_path / "degradations.jsonl")
        for i in range(10):
            ledger.append("some-code", f"detail {i}")
        assert calls["n"] == 10

    def test_operational_log_append_never_calls_fsync_below_the_bound(
        self, tmp_path, monkeypatch
    ) -> None:
        calls = {"n": 0}
        real_fsync = os.fsync

        def counting_fsync(fd):
            calls["n"] += 1
            return real_fsync(fd)

        monkeypatch.setattr(os, "fsync", counting_fsync)
        # A bound large enough that every write below is a plain append
        # (never a rewrite, whose own atomic-rename primitive fsyncs the
        # temp file for a different, orthogonal reason).
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=1_000_000)
        for i in range(10):
            log.write("heartbeat", step=i)
        assert calls["n"] == 0

    def test_transcript_log_append_never_calls_fsync_below_the_bound(
        self, tmp_path, monkeypatch
    ) -> None:
        calls = {"n": 0}
        real_fsync = os.fsync

        def counting_fsync(fd):
            calls["n"] += 1
            return real_fsync(fd)

        monkeypatch.setattr(os, "fsync", counting_fsync)
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=1_000_000)
        for i in range(10):
            transcript.write("user", f"turn {i}")
        assert calls["n"] == 0


# ── round 4, fix 3: a torn last line is tolerated, and never glued to ──────


class TestTornLastLineIsToleratedAndNeverGluedTo:
    @staticmethod
    def _corrupt_with_torn_line(path, fragment: str) -> None:
        """Simulates a crash mid-write: a fragment with no trailing newline."""
        with open(path, "a", encoding="utf-8") as handle:  # noqa: PTH123
            handle.write(fragment)

    def test_ledger_next_append_after_a_torn_line_starts_fresh(self, tmp_path) -> None:
        ledger = DegradationLedger(tmp_path / "degradations.jsonl")
        ledger.append("first", "one")
        ledger.append("second", "two")
        self._corrupt_with_torn_line(ledger.path, '{"ts": 1.0, "code": "torn-by-a-cra')

        ledger.append("third", "three")

        codes = [r.code for r in ledger.read_all()]
        assert codes == ["first", "second", "third"]

    def test_operational_log_next_append_after_a_torn_line_starts_fresh(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=1_000_000)
        log.write("first")
        log.write("second")
        self._corrupt_with_torn_line(log.path, '{"ts": 1.0, "event": "torn-by-a-cra')

        log.write("third")

        events = [r["event"] for r in log.read_all()]
        assert events == ["first", "second", "third"]

    def test_transcript_log_next_append_after_a_torn_line_starts_fresh(self, tmp_path) -> None:
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=1_000_000)
        transcript.write("user", "first")
        transcript.write("assistant", "second")
        self._corrupt_with_torn_line(transcript.path, '{"ts": 1.0, "role": "torn-by-a-cra')

        transcript.write("user", "third")

        texts = [r["text"] for r in transcript.read_all()]
        assert texts == ["first", "second", "third"]

    def test_a_torn_line_is_also_not_glued_to_across_a_crossing_rewrite(self, tmp_path) -> None:
        """The crossing-the-bound rewrite reads existing content directly
        (not through _append_line) so it needs the same guard independently.

        Bound of 150 (not 80): round 5's oversize handling now rejects a
        single record whose own encoded size exceeds max_bytes before it
        ever reaches the rewrite path, and the crossing write below
        (~93 bytes) exceeded an 80-byte bound on its own — this test needs a
        genuine crossing, not an oversize rejection.
        """
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=150)
        log.write("first")
        self._corrupt_with_torn_line(log.path, '{"ts": 1.0, "event": "torn-by-a-cra')

        log.write("this write is long enough to force a crossing rewrite")

        events = [r["event"] for r in log.read_all()]
        assert events[-1] == "this write is long enough to force a crossing rewrite"
        assert "torn-by-a-cra" not in " ".join(events)

    def test_last_byte_probe(self, tmp_path) -> None:
        path = tmp_path / "probe.jsonl"
        assert _last_byte_is_newline_or_empty(path) is True  # does not exist yet
        path.write_text("")
        assert _last_byte_is_newline_or_empty(path) is True  # empty
        path.write_text("no trailing newline")
        assert _last_byte_is_newline_or_empty(path) is False
        path.write_text("has a trailing newline\n")
        assert _last_byte_is_newline_or_empty(path) is True


# ── round 4, fix 4: concurrent appends never interleave or lose a record ───


class TestConcurrentAppendsNeverInterleaveOrLoseARecord:
    def test_many_threads_appending_below_the_bound_produce_an_exact_count(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=10_000_000)
        n_threads, n_per_thread = 8, 200

        def worker(thread_id: int) -> None:
            for i in range(n_per_thread):
                log.write("heartbeat", thread=thread_id, i=i)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30)
        assert all(not th.is_alive() for th in threads)

        records = log.read_all()
        assert len(records) == n_threads * n_per_thread
        seen = {(r["thread"], r["i"]) for r in records}
        assert len(seen) == n_threads * n_per_thread  # no duplicate, none corrupted-and-dropped

    def test_many_threads_appending_to_the_ledger_produce_an_exact_count(self, tmp_path) -> None:
        ledger = DegradationLedger(tmp_path / "degradations.jsonl")
        n_threads, n_per_thread = 8, 100

        def worker(thread_id: int) -> None:
            for i in range(n_per_thread):
                ledger.append(f"code-{thread_id}", str(i))

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30)
        assert all(not th.is_alive() for th in threads)

        assert len(ledger.read_all()) == n_threads * n_per_thread

    def test_many_threads_appending_across_a_tight_bound_never_corrupt_a_line(
        self, tmp_path
    ) -> None:
        """A tight bound forces frequent rewrites under concurrent load.
        Trimming legitimately drops old records under load, so an exact
        SURVIVING count is not asserted here — only that every surviving
        line still parses (nothing interleaved), the bound still holds, and
        (round 5) the eviction counter is EXACTLY consistent with what
        actually survived, proving the counters are not racy under
        concurrent writers even though they are plain ``int`` attributes
        (correctness comes from the per-instance lock already held for the
        whole decide-then-write, the same lock these counters are mutated
        under).
        """
        import json as jsonlib

        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=3_000)
        n_threads, n_per_thread = 6, 150

        def worker(thread_id: int) -> None:
            for i in range(n_per_thread):
                log.write("heartbeat", thread=thread_id, i=i)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30)
        assert all(not th.is_alive() for th in threads)

        raw = log.path.read_text(encoding="utf-8")
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        for ln in lines:
            jsonlib.loads(ln)  # must not raise — proves no interleaved/corrupted line
        assert log.path.stat().st_size <= 3_000

        # round 5: the eviction/rewrite counters, exact even under 6 threads.
        total_written = n_threads * n_per_thread
        assert log.rewrites > 0
        assert log.oversize_records == 0  # every record here comfortably fits alone
        assert log.evicted_records == total_written - len(lines)
