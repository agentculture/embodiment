"""The runs lane review: submits the core may have taken, stops, ends (split part)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.client import BadAnswer, CoreRefused, CoreUnavailable
from embodiment.runs.tool import TurnRef
from tests._runs_lane_review_support import (
    CONV,
    TASK,
    TURN,
    make,
    start,
)
from tests.runs_fakes import HARNESS, REPO, FakeCore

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
