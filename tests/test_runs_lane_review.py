"""The runs lane after the review of t15 (M1, M2, S3 to S6, the shutdown bound, the faults).

- One run that cannot be read never stops the others; only a core that does not answer is
  the core being down; a failing run is recorded once per cause and paused, never dropped.
- The cursor passes an end or a question only once its arrival is on disk.
- A submit the core may have taken is kept and resent with its key, never abandoned.
- A stop said while a submit is still pending cancels the run when it arrives.
- The resend never sends a key a turn is sending.
- A run the core says is terminal, or no longer has, leaves the lane's reading for good.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.client import BadAnswer, CoreUnavailable
from tests import runs_fakes
from tests._runs_lane_review_support import (
    TWO_DAYS_AGO,
    Clock,
    failing_reads,
    make,
    malformed_pages,
    start,
)
from tests.runs_fakes import FakeCore

# ── M1: one run's failure ───────────────────────────────────────────────────────────


class TestOneRunsFailure:
    @pytest.mark.parametrize(
        "error", [BadAnswer("a garbled page"), KeyError("events")], ids=["bad", "malformed"]
    )
    def test_does_not_stop_the_others(self, tmp_path: Path, error: BaseException) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        first, second = start(lane), start(lane)
        core.add(second, runs_fakes.state(second, 2, "succeeded"))
        failing_reads(core, first, error)
        lane.round()
        assert lane.book.get(second).state == book_module.SUCCEEDED
        assert lane.status()["core"] == "up"
        assert lane.book.get(first).state == book_module.ACTIVE

    def test_a_malformed_page_is_recorded_per_run_not_as_the_core(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        start(lane)
        malformed_pages(core)
        lane.round()
        assert hooks.codes() == [lane_module.DEGRADED_RUN_UNREADABLE]
        assert lane.status()["core"] != "down"

    def test_is_recorded_once_per_run_and_cause(self, tmp_path: Path) -> None:
        clock = Clock()
        core = FakeCore()
        lane, hooks = make(tmp_path, core, monotonic=clock)
        first = start(lane)
        failing_reads(core, first, BadAnswer("garbled"))
        for _ in range(4):
            lane.round()
            clock.now += 10_000
        assert hooks.codes().count(lane_module.DEGRADED_RUN_UNREADABLE) == 1

    def test_a_new_cause_is_recorded_again(self, tmp_path: Path) -> None:
        clock = Clock()
        core = FakeCore()
        lane, hooks = make(tmp_path, core, monotonic=clock)
        first = start(lane)
        inner = core.read_events
        failing_reads(core, first, BadAnswer("garbled"))
        lane.round()
        clock.now += 10_000
        core.read_events = inner  # type: ignore[method-assign]
        malformed_pages(core)
        lane.round()
        assert hooks.codes().count(lane_module.DEGRADED_RUN_UNREADABLE) == 2

    def test_is_paused_for_a_growing_while_and_never_dropped(self, tmp_path: Path) -> None:
        clock = Clock()
        core = FakeCore()
        lane, _ = make(tmp_path, core, monotonic=clock)
        first = start(lane)
        calls = failing_reads(core, first, BadAnswer("garbled"))
        lane.round()
        lane.round()  # paused: not read again yet
        assert len(calls) == 1
        clock.now += lane_module.RUN_RETRY_S + 0.1
        lane.round()
        assert len(calls) == 2
        clock.now += lane_module.RUN_RETRY_S + 0.1  # the pause doubled: still waiting
        lane.round()
        assert len(calls) == 2
        clock.now += lane_module.RUN_RETRY_S
        lane.round()
        assert len(calls) == 3
        assert lane.book.get(first).state == book_module.ACTIVE

    def test_a_run_that_reads_again_is_followed_at_once(self, tmp_path: Path) -> None:
        clock = Clock()
        core = FakeCore()
        lane, _ = make(tmp_path, core, monotonic=clock)
        first = start(lane)
        inner = core.read_events
        failing_reads(core, first, BadAnswer("garbled"))
        lane.round()
        core.read_events = inner  # type: ignore[method-assign]
        core.add(first, runs_fakes.state(first, 2, "succeeded"))
        clock.now += lane_module.RUN_RETRY_S + 0.1
        lane.round()
        assert lane.book.get(first).state == book_module.SUCCEEDED

    def test_only_a_core_that_does_not_answer_is_the_core_down(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        start(lane)
        core.down = True
        with pytest.raises(CoreUnavailable):
            lane.round()


# ── M2: an arrival that was not stored ─────────────────────────────────────────────


class TestAnArrivalNotStored:
    def test_keeps_the_cursor_and_the_run_and_is_read_again(self, tmp_path: Path) -> None:
        clock = Clock()
        core = FakeCore()
        lane, hooks = make(tmp_path, core, monotonic=clock)
        run_id = start(lane)
        core.add(run_id, runs_fakes.state(run_id, 2, "succeeded"))
        save = lane.arrivals._save
        lane.arrivals._save = lambda arrivals: False  # type: ignore[method-assign]
        lane.round()
        assert lane.book.get(run_id).state == book_module.ACTIVE
        assert lane.book.get(run_id).cursor in (None, "1")
        assert lane_module.DEGRADED_ARRIVAL in hooks.codes()
        lane.arrivals._save = save  # type: ignore[method-assign]
        clock.now += 10_000
        lane.round()
        assert lane.book.get(run_id).state == book_module.SUCCEEDED
        assert [a["arrival_id"] for a in lane.arrivals.list()] == [f"run:{run_id}:2"]

    def test_a_question_not_stored_is_not_passed(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = start(lane)
        core.add(run_id, runs_fakes.question(run_id, 2, "which colour?"))
        lane.arrivals._save = lambda arrivals: False  # type: ignore[method-assign]
        lane.round()
        assert lane.book.get(run_id).cursor in (None, "1")

    def test_an_old_end_is_still_an_arrival(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = start(lane)
        old = runs_fakes.state(run_id, 2, "failed", "it broke")
        old["time"] = TWO_DAYS_AGO
        core.add(run_id, old)
        lane.round()
        (arrival,) = lane.arrivals.list()
        assert arrival["kind"] == "failed"
        assert lane.book.get(run_id).state == book_module.FAILED
