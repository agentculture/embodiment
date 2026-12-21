"""Part of the tests in ``test_daemon_state.py``: fragments and degrade."""

from __future__ import annotations

import threading

import embodiment.daemon.state as state_mod
from embodiment.daemon.state import OperationalLog, TranscriptLog
from tests import _daemon_state_support as _support

_clean_state_env = _support._clean_state_env


# ── round 6, fix 4: a trimmed torn fragment is not an evicted record ───────


class TestTrimmedFragmentIsNotAnEvictedRecord:
    def test_trim_classifies_a_popped_fragment_separately_from_a_real_record(
        self, tmp_path
    ) -> None:
        """Hand-constructed, byte-exact content: one real JSON record
        followed by a torn fragment (no trailing newline) — exactly what an
        interrupted earlier write leaves sitting at the front of the file.
        A crossing trim forced small enough to drop both must count them
        separately.
        """
        path = tmp_path / "op.log"
        path.write_bytes(b'{"event": "first"}\n{"torn')

        dropped_records, dropped_fragments = state_mod._bounded_rewrite_append(
            path, '{"event": "second"}', max_bytes=40, low_water_bytes=20
        )

        assert dropped_records == 1
        assert dropped_fragments == 1
        assert '"second"' in path.read_text(encoding="utf-8")

    def test_fragments_dropped_is_visible_via_the_public_write_api(self, tmp_path) -> None:
        """max_bytes=150 (not a tighter bound): round 6's oversize handling
        rejects a single record whose OWN encoded size exceeds max_bytes
        before it ever reaches the rewrite path (see
        TestOversizeRecordsAreNeverWrittenCountedAndDegradeOnce), so the
        crossing write here must stay individually under the bound while
        still combining with the existing content to cross it.
        """
        log = OperationalLog(tmp_path / "op.log", max_bytes=150)
        log.write("first")
        with open(log.path, "ab") as fh:
            fh.write(b'{"event": "torn-fragment-that-will-never-parse')  # no newline
        # Individually under 150 bytes; combined with what's already on
        # disk (the real "first" record plus the torn fragment), over it.
        log.write("y" * 40)

        assert log.fragments_dropped >= 1
        status = log.status()
        assert status["fragments_dropped"] == log.fragments_dropped

    def test_fragments_dropped_is_zero_when_nothing_is_ever_torn(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=2_000)
        for i in range(400):
            log.write("heartbeat", step=i, note="a fixed-shape note to force several crossings")
        assert log.rewrites > 0
        assert log.fragments_dropped == 0


# ── round 6, fix 5: a non-serializable field degrades, never raises ────────


class TestNonSerializableFieldNeverRaisesOutOfWrite:
    def test_write_with_a_bytes_field_does_not_raise(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("evt", raw=b"x")  # must not raise

    def test_the_record_is_dropped_not_written(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("evt", raw=b"x")
        assert log.read_all() == []

    def test_write_error_names_the_field_and_its_type(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("evt", raw=b"x")
        assert log.write_errors
        assert "raw" in log.write_errors[0]
        assert "bytes" in log.write_errors[0]

    def test_write_error_never_carries_a_repr_of_the_value(self, tmp_path) -> None:
        marker = "super-secret-value-content-xyz"

        class Weird:
            def __repr__(self) -> str:
                return marker

        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("evt", odd=Weird())

        assert log.write_errors
        assert marker not in log.write_errors[0]

    def test_other_writes_still_work_after_a_serialization_failure(self, tmp_path) -> None:
        log = OperationalLog(tmp_path / "op.log", max_bytes=10**6)
        log.write("evt", raw=b"x")
        log.write("evt", step=1)
        records = log.read_all()
        assert len(records) == 1
        assert records[0]["step"] == 1

    def test_transcript_log_shares_the_same_code_path(self, tmp_path) -> None:
        transcript = TranscriptLog(tmp_path / "sess.jsonl", max_bytes=10**6)
        transcript._write({"role": "user", "text": "ok", "bad": object()})
        assert transcript.write_errors
        assert transcript.read_all() == []


# ── round 6, fix 6: on_degrade never runs while a write lock is held ───────


class TestOnDegradeNeverRunsUnderTheLock:
    def test_a_hook_that_writes_back_to_the_same_log_does_not_deadlock(self, tmp_path) -> None:
        holder: dict[str, OperationalLog] = {}

        def hook(code: str, detail: str) -> None:
            holder["log"].write("evt", x="y")

        log = OperationalLog(tmp_path / "op.log", max_bytes=100, on_degrade=hook)
        holder["log"] = log

        done = threading.Event()

        def go() -> None:
            log.write("evt", big="q" * 500)  # triggers oversize -> degrade
            done.set()

        threading.Thread(target=go, daemon=True).start()
        finished = done.wait(5)
        assert finished, "write() did not return - the hook likely deadlocked"

    def test_the_hooks_own_write_actually_lands(self, tmp_path) -> None:
        """Deliberately run through a bounded background thread, exactly
        like the sibling test above — calling ``log.write()`` directly on
        the main test thread here would, against the PRE-FIX code, deadlock
        the main thread itself with no timeout at all and hang the whole
        test run rather than just this one test failing. (Caught during
        this round's own red/green check: the first version of this test
        called ``log.write()`` unguarded and hung pytest indefinitely
        against the reverted, pre-fix module.)
        """
        holder: dict[str, OperationalLog] = {}
        calls: list[tuple[str, str]] = []

        def hook(code: str, detail: str) -> None:
            calls.append((code, detail))
            holder["log"].write("evt", from_hook=True)

        log = OperationalLog(tmp_path / "op.log", max_bytes=100, on_degrade=hook)
        holder["log"] = log

        done = threading.Event()

        def go() -> None:
            log.write("evt", big="q" * 500)
            done.set()

        threading.Thread(target=go, daemon=True).start()
        finished = done.wait(5)
        assert finished, "write() did not return - the hook likely deadlocked"
        assert calls
        assert any(r.get("from_hook") for r in log.read_all())

    def test_the_write_failure_hook_site_also_never_deadlocks(self, tmp_path) -> None:
        """The OTHER pre-existing hook site (an OSError write failure): both
        now share one call pattern, so this must be safe too."""
        blocked = tmp_path / "blocked"
        blocked.write_text("i am a file")
        holder: dict[str, OperationalLog] = {}

        def hook(code: str, detail: str) -> None:
            holder["log2"].write("evt", noted=True)

        log2 = OperationalLog(tmp_path / "ok.log", max_bytes=10**6)
        log = OperationalLog(blocked / "sub" / "op.log", max_bytes=10**6, on_degrade=hook)
        holder["log2"] = log2

        done = threading.Event()

        def go() -> None:
            log.write("evt")  # parent dir can't be created -> OSError -> degrade
            done.set()

        threading.Thread(target=go, daemon=True).start()
        assert done.wait(5), "write() did not return - the hook likely deadlocked"
        assert log2.read_all()
