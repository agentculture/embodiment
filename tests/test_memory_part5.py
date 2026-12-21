"""Part 5 of the ``tests/test_memory.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from embodiment import memory as mem
from tests._memory_support import (
    _PROMPT_SECONDS,
    _Blocking,
    _outcome,
    _record,
)

# ── 2b. the deadline ──────────────────────────────────────────────────────────


class TestTheDeadline:
    """A spoken turn never stalls on recall, and nothing leaks afterwards."""

    def test_a_slow_backend_costs_no_memories_and_exactly_one_degradation(
        self, tmp_path: Path
    ) -> None:
        """Criterion 2, the whole of it."""
        blocking = _Blocking()
        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(recall_fn=blocking))
        try:
            started = time.monotonic()
            result = room.recall("anything", deadline=0.01)
            elapsed = time.monotonic() - started

            assert result.ok is False
            assert result.records == []
            assert len(result.degradations) == 1
            assert result.degradations[0].code == mem.CODE_DEADLINE_EXCEEDED
            assert elapsed < _PROMPT_SECONDS
        finally:
            blocking.release.set()
            room.close()

    def test_a_missed_deadline_reports_no_mode(self, tmp_path: Path) -> None:
        """A call that never completed used no mode; ``None`` is the honest answer."""
        blocking = _Blocking()
        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(recall_fn=blocking))
        try:
            result = room.recall("anything", deadline=0.01)
            assert result.mode is None
            assert room.last_recall_mode is None
        finally:
            blocking.release.set()
            room.close()

    def test_the_abandoned_workers_exception_does_not_leak(self, tmp_path: Path) -> None:
        """The worker outlives its deadline and then raises. Nothing propagates."""
        blocking = _Blocking(raises=RuntimeError("the embedder died late"))
        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(recall_fn=blocking))
        try:
            assert room.recall("anything", deadline=0.01).ok is False
            blocking.release.set()
            deadline = time.monotonic() + _PROMPT_SECONDS
            while not room.abandoned and time.monotonic() < deadline:
                time.sleep(0.005)

            abandoned = room.drain_abandoned().records
            assert [d.code for d in abandoned] == [mem.CODE_ABANDONED_RECALL]
            assert abandoned[0].exception == "RuntimeError"
            assert room.drain_abandoned().records == ()
        finally:
            blocking.release.set()
            room.close()

    def test_a_later_recall_is_unaffected_by_an_earlier_timeout(self, tmp_path: Path) -> None:
        blocking = _Blocking()
        calls: list[str] = []

        def recall_fn(query: str, **kwargs: Any) -> Any:
            calls.append(query)
            if query == "slow":
                return blocking(query, **kwargs)
            return _outcome([_record("later is fine")])

        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(recall_fn=recall_fn))
        try:
            assert room.recall("slow", deadline=0.01).ok is False
            later = room.recall("fast", deadline=10.0)
            assert later.ok is True
            assert [r["text"] for r in later.records] == ["later is fine"]
        finally:
            blocking.release.set()
            room.close()

    def test_a_backend_that_raises_immediately_is_recorded_not_raised(self, tmp_path: Path) -> None:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise ValueError("store is gone")

        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(recall_fn=boom))
        try:
            result = room.recall("anything", deadline=10.0)
        finally:
            room.close()

        assert result.ok is False
        assert [d.code for d in result.degradations] == [mem.continuity.CODE_SUBSYSTEM_ERROR]
        assert result.degradations[0].exception == "ValueError"

    def test_the_default_deadline_is_well_under_a_second(self) -> None:
        assert 0 < mem.DEFAULT_DEADLINE < 1.0

    def test_the_fast_path_is_the_default(self) -> None:
        assert mem.DEFAULT_MODE == mem.FAST_MODE == "keyword"
        assert mem.DEFAULT_MODE not in mem.SEMANTIC_MODES

    def test_recall_after_close_degrades_rather_than_raising(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(
            tmp_path / "store", seams=mem.MemorySeams(recall_fn=lambda *a, **k: _outcome())
        )
        room.close()
        result = room.recall("anything", deadline=10.0)
        assert result.ok is False
        assert [d.code for d in result.degradations] == [mem.CODE_CLOSED]

    def test_close_is_idempotent(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store")
        room.close()
        room.close()

    def test_an_injected_executor_is_used_and_not_shut_down(self, tmp_path: Path) -> None:
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            room = mem.RoomMemory(
                tmp_path / "store",
                executor=executor,
                seams=mem.MemorySeams(recall_fn=lambda *a, **k: _outcome()),
            )
            assert room.recall("anything", deadline=10.0).ok is True
            room.close()
            # A host that supplied the executor still owns it.
            assert executor.submit(lambda: 1).result(timeout=_PROMPT_SECONDS) == 1
        finally:
            executor.shutdown(wait=True)

    def test_the_abandoned_ledger_is_bounded(self, tmp_path: Path) -> None:
        assert mem.MAX_ABANDONED > 0


class TestTheLedgerCountsWhatItDrops:
    """A bounded ledger that evicts without a trace is a silent degradation.

    ``deque(maxlen=…)`` drops its oldest entry and says nothing. The bound
    itself is right — unbounded growth in a daemon that runs for weeks is
    worse — but the justification that used to sit on it, *"a drain on any
    sane cadence loses nothing"*, is an assumption about the good case. It
    fails exactly during the long outage when the ledger matters most, and
    fails invisibly. So the eviction is counted.
    """

    @staticmethod
    def _fill(room: Any, count: int) -> None:
        for index in range(count):
            room._record_abandoned(
                mem.continuity.Degradation(
                    subsystem="eidetic",
                    stage="recall",
                    code=mem.CODE_ABANDONED_RECALL,
                    reason=f"entry {index}",
                )
            )

    def test_a_ledger_that_never_overflowed_reports_zero(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store", max_abandoned=8)
        try:
            self._fill(room, 8)
            assert room.abandoned_dropped == 0
            assert len(room.abandoned) == 8
        finally:
            room.close()

    def test_the_dropped_count_equals_the_overflow_exactly(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store", max_abandoned=8)
        try:
            self._fill(room, 30)
            assert room.abandoned_dropped == 22
            assert len(room.abandoned) == 8
            # The bound still holds, and it is the OLDEST that went.
            assert room.abandoned[-1].reason == "entry 29"
        finally:
            room.close()

    def test_one_drain_reports_both_the_entries_and_what_was_missed(self, tmp_path: Path) -> None:
        """The host learns "I missed N" in the SAME read that takes the entries."""
        room = mem.RoomMemory(tmp_path / "store", max_abandoned=4)
        try:
            self._fill(room, 10)
            drained = room.drain_abandoned()

            assert isinstance(drained, mem.AbandonedDrain)
            assert len(drained.records) == 4
            assert drained.dropped == 6
            assert drained.to_dict()["dropped"] == 6
        finally:
            room.close()

    def test_draining_resets_the_dropped_count(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store", max_abandoned=2)
        try:
            self._fill(room, 5)
            assert room.drain_abandoned().dropped == 3

            assert room.abandoned_dropped == 0
            after = room.drain_abandoned()
            assert after.records == ()
            assert after.dropped == 0
        finally:
            room.close()

    def test_the_count_is_exact_under_concurrent_appends(self, tmp_path: Path) -> None:
        """Workers append from their own threads; the arithmetic must still close.

        ``entries + dropped == appended`` is the invariant that makes the count
        trustworthy. A racy increment would show up here as a shortfall.
        """
        room = mem.RoomMemory(tmp_path / "store", max_abandoned=16)
        threads_count, per_thread = 8, 200
        try:
            workers = [
                threading.Thread(target=self._fill, args=(room, per_thread))
                for _ in range(threads_count)
            ]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=_PROMPT_SECONDS)

            drained = room.drain_abandoned()
            assert len(drained.records) + drained.dropped == threads_count * per_thread
            assert len(drained.records) == 16
        finally:
            room.close()

    def test_close_reports_the_dropped_count(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store", max_abandoned=2)
        self._fill(room, 7)
        report = room.close()
        assert report.abandoned_dropped == 5
        assert report.to_dict()["abandoned_dropped"] == 5

    def test_a_real_abandoned_recall_increments_the_count(self, tmp_path: Path) -> None:
        """Not just the helper: the production append path counts too."""
        blocking = _Blocking(raises=RuntimeError("late"))
        room = mem.RoomMemory(
            tmp_path / "store", max_abandoned=1, seams=mem.MemorySeams(recall_fn=blocking)
        )
        try:
            assert room.recall("anything", deadline=0.01).ok is False
            self._fill(room, 1)
            blocking.release.set()

            limit = time.monotonic() + _PROMPT_SECONDS
            while room.abandoned_dropped == 0 and time.monotonic() < limit:
                time.sleep(0.005)
            assert room.abandoned_dropped >= 1
        finally:
            blocking.release.set()
            room.close()
