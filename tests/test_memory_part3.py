"""Part 3 of the ``tests/test_memory.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from embodiment import memory as mem
from tests._memory_support import (
    _PROMPT_SECONDS,
    _outcome,
    _settle,
)

# ── 2c. shutdown ──────────────────────────────────────────────────────────────


class TestCloseAccountsForWhatIsUnfinished:
    """``close()`` must say what it is leaving behind, and bound how long it waits.

    The failure this replaces: ``close()`` returned in 0.00 s with ``pending=1``
    and told nobody which write was unfinished, while the *process* was then
    held for as long as the store lock was held (measured 1.11 s and 4.10 s;
    eidetic's embedder timeout makes 10 s reachable). A host with a bounded
    ``stop`` has only one move left — hard-exit — and at that point the heard
    line is gone with nothing anywhere saying so. The module's own promise
    ("either it is eventually written, or a degradation says it was not") was
    false on exactly that path.

    So ``close`` now returns an account. The host decides whether to wait longer
    or hard-exit; either way it holds the ids first.
    """

    @staticmethod
    def _held(release: threading.Event, entered: threading.Event) -> Any:
        """A write backend that takes the real store lock and hangs."""

        def backend(record: Any, **kwargs: Any) -> Any:
            with mem.continuity._pinned_store(kwargs["data_dir"]):
                entered.set()
                release.wait(timeout=30)
            return mem.continuity.RememberOutcome(
                ok=True, record_id=record["id"], degradation=None, raw=dict(record)
            )

        return backend

    def test_close_names_the_writes_it_could_not_confirm(self, tmp_path: Path) -> None:
        """The headline requirement: unfinished work is named, not merely counted."""
        release, entered = threading.Event(), threading.Event()
        room = mem.RoomMemory(
            tmp_path / "store", seams=mem.MemorySeams(remember_fn=self._held(release, entered))
        )
        try:
            deferred = room.remember("a heard line", deadline=0.05)
            assert deferred.degradation is not None
            assert deferred.degradation.code == mem.CODE_REMEMBER_DEFERRED
            assert entered.wait(timeout=_PROMPT_SECONDS)

            started = time.monotonic()
            report = room.close(deadline=0.05)
            elapsed = time.monotonic() - started

            assert elapsed < _PROMPT_SECONDS
            assert report.unconfirmed == (deferred.record_id,)
            assert report.landed == ()
            assert [d.code for d in report.degradations] == [mem.CODE_REMEMBER_UNCONFIRMED_AT_CLOSE]
            assert deferred.record_id in report.degradations[0].reason
            assert report.ok is False
        finally:
            release.set()
            _settle(room)

    def test_close_waits_for_a_write_that_can_finish(self, tmp_path: Path) -> None:
        release, entered = threading.Event(), threading.Event()
        room = mem.RoomMemory(
            tmp_path / "store", seams=mem.MemorySeams(remember_fn=self._held(release, entered))
        )
        try:
            deferred = room.remember("a heard line", deadline=0.05)
            assert entered.wait(timeout=_PROMPT_SECONDS)
            release.set()

            report = room.close(deadline=_PROMPT_SECONDS)

            assert report.landed == (deferred.record_id,)
            assert report.unconfirmed == ()
            assert report.degradations == ()
            assert report.ok is True
        finally:
            release.set()

    def test_close_reports_a_write_that_failed_during_the_wait(self, tmp_path: Path) -> None:
        """A failed write is neither landed nor unconfirmed — it is resolved, badly."""
        release = threading.Event()

        def failing(record: Any, **kwargs: Any) -> Any:
            release.wait(timeout=30)
            raise OSError("the store is gone")

        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(remember_fn=failing))
        try:
            deferred = room.remember("a heard line", deadline=0.05)
            release.set()
            report = room.close(deadline=_PROMPT_SECONDS)

            assert report.failed == (deferred.record_id,)
            assert report.landed == ()
            assert report.unconfirmed == ()
            assert report.ok is False
        finally:
            release.set()

    def test_close_abandons_reads_without_waiting(self, tmp_path: Path) -> None:
        """Reads lose nothing, so close never spends its deadline on one."""
        release, entered = threading.Event(), threading.Event()

        def hang(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            release.wait(timeout=30)
            return _outcome()

        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(recall_fn=hang))
        try:
            assert room.recall("anything", deadline=0.05).ok is False
            assert entered.wait(timeout=_PROMPT_SECONDS)

            started = time.monotonic()
            report = room.close(deadline=_PROMPT_SECONDS)
            elapsed = time.monotonic() - started

            assert elapsed < 1.0, f"close waited {elapsed:.2f}s on a read"
            assert report.reads_abandoned == 1
            assert report.unconfirmed == ()
            assert report.ok is True
        finally:
            release.set()

    def test_close_stops_accepting_new_work_immediately(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(
            tmp_path / "store", seams=mem.MemorySeams(recall_fn=lambda *a, **k: _outcome())
        )
        room.close()

        assert [d.code for d in room.recall("anything").degradations] == [mem.CODE_CLOSED]
        written = room.remember("too late")
        assert written.degradation is not None
        assert written.degradation.code == mem.CODE_CLOSED
        assert "NOT written" in written.degradation.reason

    def test_close_is_idempotent_and_takes_no_arguments(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store")
        first = room.close()
        second = room.close()

        assert first.ok is True
        assert second.ok is True
        assert second.unconfirmed == ()

    def test_close_never_raises_on_a_broken_executor(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store")
        room._executor.shutdown(wait=True)
        report = room.close()
        assert isinstance(report, mem.CloseReport)

    def test_the_report_carries_no_record_text(self, tmp_path: Path) -> None:
        """Room conversation never leaves the store through a report or a log."""
        release, entered = threading.Event(), threading.Event()
        secret = "the private thing that was said aloud"
        room = mem.RoomMemory(
            tmp_path / "store", seams=mem.MemorySeams(remember_fn=self._held(release, entered))
        )
        try:
            room.remember(secret, deadline=0.05)
            assert entered.wait(timeout=_PROMPT_SECONDS)
            report = room.close(deadline=0.05)

            rendered = repr(report) + str(report.to_dict())
            assert secret not in rendered
            for word in secret.split():
                if len(word) > 4:
                    assert word not in rendered
        finally:
            release.set()
            _settle(room)

    def test_a_deferred_write_is_also_recorded_on_the_ledger_at_close(self, tmp_path: Path) -> None:
        """A host that only drains the ledger still learns about it."""
        release, entered = threading.Event(), threading.Event()
        room = mem.RoomMemory(
            tmp_path / "store", seams=mem.MemorySeams(remember_fn=self._held(release, entered))
        )
        try:
            room.remember("a heard line", deadline=0.05)
            assert entered.wait(timeout=_PROMPT_SECONDS)
            room.close(deadline=0.05)

            assert mem.CODE_REMEMBER_UNCONFIRMED_AT_CLOSE in {
                d.code for d in room.drain_abandoned().records
            }
        finally:
            release.set()
            _settle(room)

    def test_the_default_close_deadline_is_bounded_and_named(self) -> None:
        import inspect

        default = inspect.signature(mem.RoomMemory.close).parameters["deadline"].default
        assert default == mem.DEFAULT_CLOSE_DEADLINE
        assert 0 < mem.DEFAULT_CLOSE_DEADLINE <= 5.0
