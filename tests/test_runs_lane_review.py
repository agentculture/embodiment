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

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.client import BadAnswer, CoreRefused, CoreUnavailable
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import TurnRef
from tests import runs_fakes
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore, Hooks

CONV = "conv-1"
TURN = TurnRef(CONV, "voice-1", "start a run to fix the tests")
TASK = "fix the failing tests"
CONFIG = RunsConfig(agent_id=AGENT, harnesses=(HARNESS,), repos=(REPO,))
TWO_DAYS_AGO = "2026-12-11T12:00:00Z"


class Clock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(tmp_path: Path, core: FakeCore, **kwargs: Any) -> tuple[lane_module.RunsLane, Hooks]:
    book = book_module.RunBook(tmp_path / book_module.RUNS_NAME)
    arrivals = arrivals_module.ArrivalStore(tmp_path / arrivals_module.ARRIVALS_NAME)
    lane = lane_module.RunsLane(
        CONFIG, book, arrivals, client_factory=lambda timeout: core, **kwargs
    )
    hooks = Hooks()
    hooks.bind(lane)
    return lane, hooks


def start(lane: lane_module.RunsLane) -> str:
    answer = lane.submit(TASK, REPO, HARNESS, TURN)
    assert answer.startswith(lane_module.STARTED)
    return answer.split()[1].rstrip(":")


def malformed_pages(core: FakeCore) -> None:
    """Every page the core sends lacks its events: a KeyError inside ``follow_events``."""
    inner = core.read_events

    def reading(rid: str, after: int = 0, limit: Any = None) -> Any:
        page = dict(inner(rid, after, limit))
        del page["events"]
        return page

    core.read_events = reading  # type: ignore[method-assign]


def failing_reads(core: FakeCore, run_id: str, error: BaseException) -> list[int]:
    """Make reads of *run_id* raise *error*; returns the list counting those reads."""
    calls: list[int] = []
    inner = core.read_events

    def reading(rid: str, after: int = 0, limit: Any = None) -> Any:
        if rid == run_id:
            calls.append(after)
            raise error
        return inner(rid, after, limit)

    core.read_events = reading  # type: ignore[method-assign]
    return calls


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


# ── S3: a submit the core may have taken ───────────────────────────────────────────


def _accept_then(core: FakeCore, error: BaseException) -> None:
    inner = core.submit

    def submitting(*args: Any, **kwargs: Any) -> Any:
        inner(*args, **kwargs)  # the core took it; the answer is lost
        raise error

    core.submit = submitting  # type: ignore[method-assign]


def _lost(key_carrying: bool) -> CoreUnavailable:
    exc = CoreUnavailable("/run/core.sock", "timed out")
    exc.idempotency_key = "set-by-the-client" if key_carrying else None
    return exc


class TestASubmitTheCoreMayHaveTaken:
    @pytest.mark.parametrize(
        "error",
        [
            _lost(True),
            BadAnswer("not the contract's shape"),
            CoreRefused(503, {"code": "unavailable", "message": "busy"}),
        ],
        ids=["lost-answer", "bad-answer", "refused-unavailable"],
    )
    def test_is_kept_and_the_resend_finds_the_same_run(
        self, tmp_path: Path, error: BaseException
    ) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        inner = core.submit
        _accept_then(core, error)
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        assert answer.startswith(lane_module.REFUSE_UNCONFIRMED)
        (planned,) = lane.book.pending_submits()
        assert any(planned.key in reason for _, reason in hooks.recorded)
        core.submit = inner  # type: ignore[method-assign]
        lane.round()
        assert len(core.runs) == 1
        (run,) = lane.book.unfinished()
        assert run.key == planned.key

    def test_a_core_that_was_never_reached_is_abandoned(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.down = True  # the version check fails: nothing was sent
        lane, _ = make(tmp_path, core)
        assert lane.submit(TASK, REPO, HARNESS, TURN).startswith(lane_module.REFUSE_UNAVAILABLE)
        assert lane.book.pending_submits() == []

    def test_a_refusal_that_means_not_taken_is_abandoned(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.refuse = "denied"
        lane, _ = make(tmp_path, core)
        lane.submit(TASK, REPO, HARNESS, TURN)
        assert lane.book.pending_submits() == []

    def test_a_late_lost_answer_is_kept_too(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        lane, _ = make(tmp_path, core, submit_deadline=0.1)
        lane.submit(TASK, REPO, HARNESS, TURN)
        core.down = True
        inner_check = core._check

        def lost() -> None:
            raise _lost(True)

        core._check = lost  # type: ignore[method-assign]
        core.hold.set()
        time.sleep(0.3)
        core._check = inner_check  # type: ignore[method-assign]
        core.down = False
        assert len(lane.book.pending_submits()) == 1


# ── S4: stop while a submit is pending ─────────────────────────────────────────────


class TestStopWhileASubmitIsPending:
    def test_the_run_is_cancelled_when_it_arrives(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        lane, _ = make(tmp_path, core, submit_deadline=0.1)
        lane.submit(TASK, REPO, HARNESS, TURN)
        answer = lane.cancel(None, TURN)
        assert answer.startswith(lane_module.CANCEL_PENDING)
        core.hold.set()
        deadline = time.monotonic() + 5
        while not core.cancels and time.monotonic() < deadline:
            time.sleep(0.01)
        (sent,) = core.cancels
        (run_id,) = core.runs
        assert sent["run_token"] == core.tokens[run_id]

    def test_a_stop_in_another_conversation_does_not_touch_it(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        lane, _ = make(tmp_path, core, submit_deadline=0.1)
        lane.submit(TASK, REPO, HARNESS, TURN)
        other = TurnRef("conv-2", "typed-1", "stop")
        assert lane.cancel(None, other).startswith(lane_module.REFUSE_NO_RUN)
        core.hold.set()
        time.sleep(0.3)
        assert core.cancels == []


# ── S5: the resend never races a turn ──────────────────────────────────────────────


def test_the_resend_skips_a_key_a_turn_planned_while_it_read(tmp_path: Path) -> None:
    core = FakeCore()
    lane, _ = make(tmp_path, core)
    real_pending = lane.book.pending_submits

    def pending_with_a_turn() -> Any:
        with lane._lock:
            lane._inflight.add("gwen-race")
        request = {"task": TASK, "repo": REPO, "harness": HARNESS, "turn": "voice-9"}
        lane.book.plan(CONV, "gwen-race", request)
        return real_pending()

    lane.book.pending_submits = pending_with_a_turn  # type: ignore[method-assign]
    lane.round()
    assert core.submits == []


# ── S6: runs that must leave the reading ───────────────────────────────────────────


class TestRunsThatEnd:
    def test_a_run_the_core_says_is_terminal_is_ended_from_its_answer(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = start(lane)
        core.runs[run_id].update(terminal=True, state="failed", state_reason="the worker died")
        lane.round()
        assert lane.book.get(run_id).state == book_module.FAILED
        (arrival,) = lane.arrivals.list()
        assert arrival["text"] == "the worker died"
        core.reads.clear()
        lane.round()
        assert core.reads == []
        assert [r["state"] for r in hooks.kinds("run")] == ["started", "failed"]

    def test_a_run_the_core_no_longer_has_is_gone_for_good(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = start(lane)
        del core.runs[run_id]
        lane.round()
        assert lane.book.get(run_id).state == book_module.GONE
        assert lane.book.token(run_id) is None
        again, later = make(tmp_path, core)  # a restart
        again.round()
        assert later.codes() == []
        assert hooks.codes() == [lane_module.DEGRADED_RUN_GONE]
        assert again.status()["runs"][book_module.GONE] == 1


# ── the shutdown bound and the faults ──────────────────────────────────────────────


def test_a_resend_that_hangs_does_not_hold_the_lanes_stop(tmp_path: Path) -> None:
    book = book_module.RunBook(tmp_path / book_module.RUNS_NAME)
    request = {"task": TASK, "repo": REPO, "harness": HARNESS, "turn": "voice-1"}
    book.plan(CONV, "gwen-killed", request)
    core = FakeCore()
    core.hold = threading.Event()
    lane, _ = make(tmp_path, core, submit_deadline=0.2, poll_s=0.01)
    lane.start()
    try:
        deadline = time.monotonic() + 5
        while not core.submits and time.monotonic() < deadline:
            time.sleep(0.01)
        started = time.monotonic()
        assert lane.stop(1.0)
        assert time.monotonic() - started < 1.0
        assert len(core.submits) == 1  # never sent twice while the first hangs
    finally:
        core.hold.set()


def test_each_fault_is_recorded_once_per_outage(tmp_path: Path) -> None:
    core = FakeCore()
    lane, hooks = make(tmp_path, core)
    outcomes = [KeyError("x"), KeyError("x"), None, KeyError("x")]

    def round_once() -> None:
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome

    lane.round = round_once  # type: ignore[method-assign]
    for _ in range(4):
        lane._tick()
    assert hooks.codes() == [lane_module.DEGRADED_LANE_FAULT] * 2
    assert not any(hooks.once)


def test_a_core_never_asked_is_not_reported_up(tmp_path: Path) -> None:
    """With nothing to read, the lane makes no call: the core stays unknown."""
    core = FakeCore()
    core.down = True
    lane, _ = make(tmp_path, core)
    lane.round()
    assert lane.status()["core"] == "unknown"
