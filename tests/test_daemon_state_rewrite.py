"""Part of the tests in ``test_daemon_state.py``: rewrite counters and oversize."""

from __future__ import annotations

import embodiment.daemon.state as state_mod
import embodiment.daemon.state.jsonl as state_jsonl
from embodiment.daemon.state import OVERSIZE_RECORD_CODE, DaemonState, OperationalLog, TranscriptLog
from tests import _daemon_state_support as _support

_clean_state_env = _support._clean_state_env
_unwritable_tempdir = _support._unwritable_tempdir


# ── round 4, fix 5: a performance regression test that asserts operation ───
#    counts, not wall-clock, so it cannot flake


class TestRewriteHelperCallCountRegressionGuard:
    @staticmethod
    def _spy_on_rewrite(monkeypatch) -> dict:
        calls = {"n": 0}
        real_rewrite = state_mod._bounded_rewrite_append

        def counting_rewrite(*args, **kwargs):
            calls["n"] += 1
            return real_rewrite(*args, **kwargs)

        monkeypatch.setattr(state_jsonl, "_bounded_rewrite_append", counting_rewrite)
        return calls

    def test_zero_rewrites_for_writes_that_stay_under_the_bound(
        self, tmp_path, monkeypatch
    ) -> None:
        calls = self._spy_on_rewrite(monkeypatch)

        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=1_000_000)
        for i in range(300):
            log.write("heartbeat", step=i, note="roughly a ninety byte event payload, more or less")

        assert calls["n"] == 0

    def test_a_small_number_of_rewrites_for_writes_that_repeatedly_cross_the_bound(
        self, tmp_path, monkeypatch
    ) -> None:
        calls = self._spy_on_rewrite(monkeypatch)

        n_writes = 2_000
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=20_000)
        for i in range(n_writes):
            log.write("heartbeat", step=i, note="roughly a ninety byte event payload, more or less")

        # Measured empirically at 45 for this exact scenario; asserted with
        # generous margin (10x) so the test is robust to minor record-size
        # or JSON-formatting drift while still failing hard on a regression
        # back to "one rewrite per write" (which would be 2000, not < 200).
        assert 0 < calls["n"] < n_writes // 10

    def test_a_write_that_crosses_the_bound_rewrites_exactly_once(
        self, tmp_path, monkeypatch
    ) -> None:
        """Updated for round 5's oversize handling: a record whose own
        encoded size ALONE exceeds max_bytes is now never written and never
        reaches the rewrite helper at all (see
        TestOversizeRecordsAreNeverWrittenCountedAndDegradeOnce) — so this
        test crosses the bound with two writes, each individually under
        max_bytes, whose combined size is what forces exactly one rewrite.
        """
        calls = self._spy_on_rewrite(monkeypatch)

        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=100)
        log.write("first")  # 45 bytes on disk — comfortably under 100 alone
        log.write("this second write is long enough to cross the tiny bound")  # 96 alone

        assert calls["n"] == 1


# ── round 5, fix: a bounded buffer counts what it drops ────────────────────


class TestEvictionRewriteCountersAreExactAndVisible:
    """`` evicted_records`` / ``rewrites`` — pre-existing gap, not new to round
    4: a trim silently dropped records and nothing anywhere recorded it.
    """

    def test_zero_evictions_and_zero_rewrites_when_nothing_is_ever_trimmed(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=1_000_000)
        for i in range(200):
            log.write("heartbeat", step=i)
        assert log.evicted_records == 0
        assert log.rewrites == 0

    def test_evicted_records_equals_written_minus_currently_present(self, tmp_path) -> None:
        """The exact, algorithm-independent invariant: nothing but eviction
        ever removes a record once it is written (this scenario keeps every
        record comfortably under max_bytes individually, so none is ever
        oversize-rejected either) — so after N writes, the running eviction
        count must equal N minus however many records currently survive on
        disk, regardless of exactly when or how many each individual rewrite
        dropped. Proven across "a known sequence of crossings": max_bytes is
        small enough that this triggers many rewrites over 400 writes.
        """
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=2_000)
        n_writes = 400
        for i in range(n_writes):
            log.write("heartbeat", step=i, note="a fixed-shape note to force several crossings")

        assert log.rewrites > 0
        assert log.oversize_records == 0
        surviving = len(log.read_all())
        assert log.evicted_records == n_writes - surviving

    def test_rewrites_counts_exactly_how_many_times_the_rewrite_helper_ran(
        self, tmp_path, monkeypatch
    ) -> None:
        real_rewrite = state_mod._bounded_rewrite_append
        spy_calls = {"n": 0}

        def counting(*args, **kwargs):
            spy_calls["n"] += 1
            return real_rewrite(*args, **kwargs)

        monkeypatch.setattr(state_jsonl, "_bounded_rewrite_append", counting)

        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=2_000)
        for i in range(400):
            log.write("heartbeat", step=i, note="a fixed-shape note to force several crossings")

        assert log.rewrites == spy_calls["n"]
        assert log.rewrites > 0

    def test_transcript_log_gets_the_same_counters_one_shared_implementation(
        self, tmp_path
    ) -> None:
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=2_000)
        n_writes = 400
        for i in range(n_writes):
            transcript.write("user", f"turn {i} of a rambling conversation about nothing much")

        assert transcript.rewrites > 0
        surviving = len(transcript.read_all())
        assert transcript.evicted_records == n_writes - surviving

    def test_counters_appear_in_the_bounded_logs_own_status(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=2_000)
        for i in range(400):
            log.write("heartbeat", step=i, note="a fixed-shape note to force several crossings")

        status = log.status()
        assert status["rewrites"] == log.rewrites
        assert status["evicted_records"] == log.evicted_records
        assert status["oversize_records"] == log.oversize_records

    def test_counters_appear_in_daemon_state_status(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state", operational_log_max_bytes=2_000)
        for i in range(400):
            state.operational_log.write(
                "heartbeat", step=i, note="a fixed-shape note to force several crossings"
            )

        status = state.status()
        ol = status["operational_log"]
        assert ol["rewrites"] > 0
        assert ol["evicted_records"] > 0
        assert ol["oversize_records"] == 0

    def test_counters_appear_in_daemon_state_status_even_in_no_persistence_mode(
        self, tmp_path, _unwritable_tempdir
    ) -> None:
        blocked = tmp_path / "blocked"
        blocked.write_text("i am a file")
        state = DaemonState(blocked / "sub" / "state")

        status = state.status()

        ol = status["operational_log"]
        assert ol["evicted_records"] == 0
        assert ol["rewrites"] == 0
        assert ol["oversize_records"] == 0

    def test_counters_are_never_persisted_to_disk(self, tmp_path) -> None:
        """In-memory only, as instructed — a fresh instance over the SAME
        file starts back at zero even though the file itself still carries
        the trimming history the old instance produced."""
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=2_000)
        for i in range(400):
            log.write("heartbeat", step=i, note="a fixed-shape note to force several crossings")
        assert log.evicted_records > 0

        reopened = OperationalLog(tmp_path / "embodiment.log", max_bytes=2_000)
        assert reopened.evicted_records == 0
        assert reopened.rewrites == 0
        assert reopened.oversize_records == 0


class TestOversizeRecordsAreNeverWrittenCountedAndDegradeOnce:
    def test_an_oversize_record_is_never_written(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=200)
        log.write("heartbeat", note="x" * 5_000)  # far larger than the 200-byte bound

        assert log.read_all() == []
        assert not log.path.exists() or log.path.stat().st_size == 0

    def test_an_oversize_record_never_grows_an_existing_file(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=200)
        log.write("heartbeat", step=1)
        size_before = log.path.stat().st_size

        log.write("heartbeat", note="x" * 5_000)

        assert log.path.stat().st_size == size_before
        assert [r["step"] for r in log.read_all() if "step" in r] == [1]

    def test_an_oversize_record_is_counted_every_time_it_happens(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=200)
        for _ in range(5):
            log.write("heartbeat", note="x" * 5_000)
        assert log.oversize_records == 5

    def test_an_oversize_record_degrades_exactly_once_per_log_instance(self, tmp_path) -> None:
        degradations: list[tuple[str, str]] = []
        log = OperationalLog(
            tmp_path / "embodiment.log",
            max_bytes=200,
            on_degrade=lambda code, detail: degradations.append((code, detail)),
        )
        for _ in range(7):
            log.write("heartbeat", note="x" * 5_000)

        oversize = [d for d in degradations if d[0] == OVERSIZE_RECORD_CODE]
        assert len(oversize) == 1
        assert log.oversize_records == 7

    def test_a_second_oversize_size_still_only_degrades_once_even_if_different(
        self, tmp_path
    ) -> None:
        degradations: list[tuple[str, str]] = []
        log = OperationalLog(
            tmp_path / "embodiment.log",
            max_bytes=200,
            on_degrade=lambda code, detail: degradations.append((code, detail)),
        )
        log.write("heartbeat", note="x" * 5_000)
        log.write("heartbeat", note="y" * 9_000)  # a different, also-oversize record

        oversize = [d for d in degradations if d[0] == OVERSIZE_RECORD_CODE]
        assert len(oversize) == 1
        assert log.oversize_records == 2

    def test_degradation_detail_carries_only_the_byte_count_and_bound(self, tmp_path) -> None:
        degradations: list[tuple[str, str]] = []
        marker = "the-secret-transcript-text-must-never-appear-anywhere"
        transcript = TranscriptLog(
            tmp_path / "sess.jsonl",
            max_bytes=100,
            on_degrade=lambda code, detail: degradations.append((code, detail)),
        )
        transcript.write("user", marker * 20)  # far over the 100-byte bound

        assert degradations
        code, detail = degradations[0]
        assert code == OVERSIZE_RECORD_CODE
        assert marker not in detail
        assert "100" in detail  # the configured bound
        assert any(ch.isdigit() for ch in detail.replace("100", ""))  # the byte count too

    def test_marker_text_never_reaches_status_write_errors_or_the_file(self, tmp_path) -> None:
        marker = "the-secret-transcript-text-must-never-appear-anywhere"
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=100)
        transcript.write("user", marker * 20)

        assert marker not in str(transcript.status())
        assert marker not in " ".join(transcript.write_errors)
        assert not transcript.path.exists() or marker not in transcript.path.read_text(
            encoding="utf-8"
        )

    def test_a_record_exactly_at_the_bound_is_not_oversize(self, tmp_path) -> None:
        """The oversize gate is ``>``, not ``>=`` — a record that exactly
        fills the bound is legitimate, not rejected. Captures one record's
        EXACT serialized bytes and replays them through the internal helper
        directly (bypassing ``write()``, which would mint a fresh timestamp
        of possibly different length and make the byte count non-
        deterministic) so the boundary check itself is exact, not timing-
        dependent.
        """
        probe = OperationalLog(tmp_path / "probe.log", max_bytes=1_000_000)
        probe.write("first")
        exact_line = probe.path.read_text(encoding="utf-8").rstrip("\n")
        exact_size = len(exact_line.encode("utf-8")) + 1

        log = OperationalLog(tmp_path / "embodiment.log", max_bytes=exact_size)
        with log._lock:
            log._append_or_rewrite(exact_line)

        assert log.oversize_records == 0
        assert len(log.read_all()) == 1
