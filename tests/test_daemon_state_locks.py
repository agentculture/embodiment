"""Part of the tests in ``test_daemon_state.py``: locks and trim."""

from __future__ import annotations

import json
import os
import threading
import time

import embodiment.daemon.state as state_mod
from embodiment.daemon.state import (
    DaemonState,
    OperationalLog,
    TranscriptLog,
    _last_byte_is_newline_or_empty,
)
from tests import _daemon_state_support as _support

_clean_state_env = _support._clean_state_env


# ── round 6, fix 1: one lock per PATH, process-wide; cached transcripts ────


class TestOnePathOneLockAndCachedTranscripts:
    def test_open_transcript_twice_returns_the_same_object(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        a = state.open_transcript("s")
        b = state.open_transcript("s")
        assert a is b

    def test_a_different_max_bytes_on_the_second_call_is_ignored(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        a = state.open_transcript("s", max_bytes=1_000)
        b = state.open_transcript("s", max_bytes=5_000)
        assert a is b
        assert a.max_bytes == 1_000

    def test_different_session_ids_get_different_objects(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        a = state.open_transcript("s1")
        b = state.open_transcript("s2")
        assert a is not b
        assert a.path != b.path

    def test_two_raw_transcript_log_instances_on_one_path_share_one_lock(self, tmp_path) -> None:
        path = tmp_path / "shared.jsonl"
        a = TranscriptLog(path, max_bytes=3_000)
        b = TranscriptLog(path, max_bytes=3_000)
        assert a is not b
        assert a._lock is b._lock

    def test_two_daemon_states_on_the_same_dir_share_the_ledger_and_log_locks(
        self, tmp_path
    ) -> None:
        d = tmp_path / "state"
        s1 = DaemonState(d)
        s2 = DaemonState(d)
        assert s1.ledger._lock is s2.ledger._lock
        assert s1.operational_log._lock is s2.operational_log._lock

    def test_the_probes_scenario_via_cached_open_transcript_exact_accounting(
        self, tmp_path
    ) -> None:
        """Reproduces the reviewers' probe exactly (two open_transcript calls
        for the same session id, two threads each writing 400 records over a
        3 kB bound) through the public API. With caching, ``a is b``, so
        there is only ONE object's own counters to reason about — and the
        exact invariant holds: records currently on disk plus everything
        that object's own eviction count claims must equal everything
        written, with the file never exceeding its bound.
        """
        state = DaemonState(tmp_path / "state")
        a = state.open_transcript("s", max_bytes=3_000)
        b = state.open_transcript("s", max_bytes=3_000)
        assert a is b

        def worker(key: str) -> None:
            for i in range(400):
                a.write("user", f"{key}-{i} " + "z" * 30)

        t1 = threading.Thread(target=worker, args=("A",))
        t2 = threading.Thread(target=worker, args=("B",))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        assert not t1.is_alive()
        assert not t2.is_alive()

        assert a.path.stat().st_size <= 3_000
        records = a.read_all()
        written = 800
        assert len(records) + a.evicted_records == written

    def test_two_raw_instances_on_one_path_share_a_lock_and_never_corrupt(self, tmp_path) -> None:
        """Even bypassing DaemonState's caching — constructing TranscriptLog
        directly twice on the same path, as the reviewers' probe originally
        did — the shared per-path lock guarantees no byte-level corruption
        and the bound is never exceeded. Two SEPARATE Python objects' own
        eviction counters are independently kept and are not expected to sum
        to a meaningful total across two different objects (that
        attribution problem is exactly what caching removes — see the test
        above, which IS exact because there is only one object there).
        """
        path = tmp_path / "shared.jsonl"
        a = TranscriptLog(path, max_bytes=3_000)
        b = TranscriptLog(path, max_bytes=3_000)

        def worker(log: TranscriptLog, key: str) -> None:
            for i in range(400):
                log.write("user", f"{key}-{i} " + "z" * 30)

        t1 = threading.Thread(target=worker, args=(a, "A"))
        t2 = threading.Thread(target=worker, args=(b, "B"))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        assert not t1.is_alive()
        assert not t2.is_alive()

        raw = path.read_text(encoding="utf-8")
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        for ln in lines:
            json.loads(ln)  # must not raise — no interleaved/corrupted line
        assert path.stat().st_size <= 3_000


# ── round 6, fix 2: the torn-tail prefix byte counts toward the bound ──────


class TestTornTailPrefixByteCountsTowardTheBound:
    def test_prefix_byte_never_pushes_the_file_over_the_bound(self, tmp_path) -> None:
        """Deterministic, byte-exact version of the reviewers' finding: a
        torn 1-byte tail plus a line chosen so existing+line alone lands
        EXACTLY at max_bytes — which only fits if the prefix byte the write
        must also add is (wrongly) not counted. The fixed code must instead
        take the rewrite path and keep the file within bound.
        """
        path = tmp_path / "op.log"
        path.write_bytes(b"{")  # a 1-byte torn fragment, no trailing newline

        line = "x" * 10
        encoded_len = len(line.encode("utf-8")) + 1  # + this line's own newline
        max_bytes = 1 + encoded_len  # existing(1) + line_with_newline — NO prefix counted

        log = OperationalLog(path, max_bytes=max_bytes)
        with log._lock:
            log._append_or_rewrite(line)

        assert log.path.stat().st_size <= max_bytes

    def test_prefix_byte_never_pushes_over_the_bound_across_many_record_sizes(
        self, tmp_path
    ) -> None:
        """A sweep instead of hunting for one exact boundary value (which the
        reviewers' probe does and which can miss depending on timestamp
        digit width) — the invariant must hold for every size, not just one
        lucky hit.
        """
        for n in range(1, 100, 7):
            path = tmp_path / f"op-{n}.log"
            log = OperationalLog(path, max_bytes=200)
            log.write("seed")
            with open(path, "ab") as fh:
                fh.write(b"{")  # torn, no trailing newline
            log.write("y" * n)
            assert log.path.stat().st_size <= 200


# ── round 6, fix 3: an unreadable tail is treated as dirty, never as clean ─


class TestUnreadableTailIsTreatedAsDirty:
    def test_0200_torn_tail_does_not_glue_the_new_record(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("first")
        with open(log.path, "ab") as fh:
            fh.write(b'{"torn')  # no trailing newline
        os.chmod(log.path, 0o200)  # write-only: the tail probe cannot read it
        try:
            log.write("second")
        finally:
            os.chmod(log.path, 0o600)

        events = [r["event"] for r in log.read_all()]
        assert "second" in events

    def test_probe_error_is_counted(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("first")
        with open(log.path, "ab") as fh:
            fh.write(b'{"torn')
        os.chmod(log.path, 0o200)
        try:
            log.write("second")
        finally:
            os.chmod(log.path, 0o600)

        assert log.probe_errors >= 1
        assert log.status()["probe_errors"] >= 1

    def test_probe_tail_directly_treats_a_read_error_as_dirty_and_reports_it(
        self, tmp_path
    ) -> None:
        path = tmp_path / "unreadable.jsonl"
        path.write_bytes(b"no newline here")
        os.chmod(path, 0o200)
        try:
            needs_prefix, probe_error = state_mod._probe_tail(path)
        finally:
            os.chmod(path, 0o600)
        assert needs_prefix is True
        assert probe_error is True

    def test_probe_tail_on_a_nonexistent_file_is_not_an_error(self, tmp_path) -> None:
        needs_prefix, probe_error = state_mod._probe_tail(tmp_path / "does-not-exist")
        assert needs_prefix is False
        assert probe_error is False

    def test_last_byte_wrapper_returns_false_on_a_read_error(self, tmp_path) -> None:
        """The thin boolean wrapper: an unreadable tail is no longer read as
        "confirmed clean" — the old, buggy default this round replaces."""
        path = tmp_path / "unreadable.jsonl"
        path.write_bytes(b"content\n")
        os.chmod(path, 0o200)
        try:
            result = _last_byte_is_newline_or_empty(path)
        finally:
            os.chmod(path, 0o600)
        assert result is False


# ── review finding 11: the trim is linear, not lines × dropped ─────────────


class TestTheTrimIsLinearInTheLog:
    def test_trimming_fifteen_thousand_lines_is_fast(self) -> None:
        """The old loop re-summed every remaining line per popped line —
        O(lines × dropped) under the path lock: 1.15 s for a 1 MB log on the
        rig, 2.5 s for this 1.2 MB input here (15k lines trimmed to 5%).
        A running total decremented per dropped line makes it one pass;
        measured at 15 ms after the change. The bound is ~16× that so a
        loaded parallel run does not flake, and 100× below the old cost.
        """
        lines = [json.dumps({"event": "e", "seq": i, "pad": "x" * 40}) for i in range(15_000)]
        combined = ("\n".join(lines) + "\n").encode("utf-8")
        low_water = len(combined) // 20

        started = time.perf_counter()
        trimmed, dropped_records, dropped_fragments = state_mod._trim_to_low_water(
            combined, low_water
        )
        elapsed = time.perf_counter() - started

        assert elapsed < 0.25, f"trim took {elapsed:.3f}s"
        assert len(trimmed) <= low_water
        assert dropped_fragments == 0
        assert dropped_records == 15_000 - trimmed.count(b"\n")
        # The newest lines survive, oldest are gone, and the file stays valid JSONL.
        assert trimmed.endswith(b"\n")
        assert json.loads(trimmed.splitlines()[-1])["seq"] == 14_999
        assert json.loads(trimmed.splitlines()[0])["seq"] == dropped_records

    def test_the_trim_result_is_byte_identical_to_the_old_algorithm(self) -> None:
        """Same output as a line-by-line re-sum on a small mixed input."""
        combined = b'{"a": 1}\ntorn\n{"b": 2}\n{"c": 3}\n{"d": 4}\n'
        low_water = len(b'{"c": 3}\n{"d": 4}\n') + 2
        trimmed, records, fragments = state_mod._trim_to_low_water(combined, low_water)
        assert trimmed == b'{"c": 3}\n{"d": 4}\n'
        assert (records, fragments) == (2, 1)
