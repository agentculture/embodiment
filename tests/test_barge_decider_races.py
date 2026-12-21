"""The barge-in decider's races and edges: the review of PR 141 (S1, S2, N2, N6), a reply
still being generated, and a daemon that has closed."""

from __future__ import annotations

import threading
import time
from typing import Any

from embodiment.contract import ModelResponse
from embodiment.daemon import barge_decider as barge_module
from tests import _daemon_app_support as _support
from tests._barge_decider_support import FakeDecider, Rig
from tests._daemon_app_support import make_complete
from tests._daemon_app_support_fakes import REPLY

harness = _support.harness
ONSET, TRANSCRIPT = barge_module.ONSET_BOUND_S, barge_module.TRANSCRIPT_BOUND_S


def _wait(predicate: Any, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class TestOwnership:
    def test_a_transcript_after_the_bound_claimed_the_segment_is_a_turn(self, harness: Any) -> None:
        """S1: the bound and the transcript race; exactly one owns the segment."""
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset()
        rig.fire(ONSET)
        rig.stopped()
        real_count = rig.app._barge.count

        def count(name: str) -> None:
            real_count(name)
            if name == "bound_expiries":
                rig.transcript("who is it for")  # lands right after the bound's claim

        rig.app._barge.count = count  # type: ignore[method-assign]
        rig.fire(TRANSCRIPT)
        assert rig.stops() >= 1
        assert rig.status()["dropped"] == 0
        assert rig.wait_turns(1)

    def test_two_barge_ins_of_one_interruption_keep_both_turns_in_order(self, harness: Any) -> None:
        """S2: the second take-over must not supersede the first one's turn."""
        gate = threading.Event()
        base = make_complete()
        calls = {"n": 0}

        def complete(messages: Any, tools: Any = None) -> Any:
            calls["n"] += 1
            if calls["n"] >= 2:  # the first call is the rig's own turn
                gate.wait(5)
            return base(messages, tools)

        rig = Rig(harness, decider=FakeDecider(probability=0.9), complete=complete)
        jobs: list[Any] = []
        rig.app._barge_spawn = jobs.append
        for item, words in (("a", "Gwen wait"), ("b", "what time is it")):
            rig.onset(item)
            rig.stopped(item)
            rig.transcript(words, item=item)
        jobs[0]()
        assert _wait(lambda: rig.app.status()["turns"]["in_flight"] == 1)
        jobs[1]()
        assert rig.app.status()["turns"]["superseded"] == 0
        gate.set()
        assert rig.wait_turns(2)
        users = [m["content"] for m in rig.app._window_now() if m.get("role") == "user"]
        assert users[-2:] == ["Gwen wait", "what time is it"]

    def test_the_default_lane_runs_decisions_one_at_a_time_in_order(self) -> None:
        from embodiment.daemon.app.dx.barge_lane import DecisionLane

        lane, seen, done = DecisionLane(), [], threading.Event()

        def boom() -> None:
            raise RuntimeError("a job that raises")

        lane(lambda: (time.sleep(0.05), seen.append(1)))
        lane(boom)
        lane(lambda: (seen.append(2), done.set()))
        assert done.wait(5)
        assert (seen, lane.dropped) == ([1, 2], 1)

    def test_the_default_timer_runs_its_job_once(self) -> None:
        from embodiment.daemon.app.dx.barge_lane import start_timer

        fired = threading.Event()
        timer = start_timer(0.01, fired.set)
        assert fired.wait(5)
        assert getattr(timer, "daemon", False) is True

    def test_a_second_transcript_for_a_segment_being_decided_is_no_turn(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        jobs: list[Any] = []
        rig.app._barge_spawn = jobs.append
        rig.onset("a")
        rig.transcript("hm", item="a")
        rig.transcript("hm", item="a")
        assert len(jobs) == 1
        jobs[0]()
        assert not rig.wait_turns(1, timeout=0.5)


class TestFailuresAreBargeIns:
    def test_a_decision_that_cannot_be_queued_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))

        def refuse(job: Any) -> None:
            del job  # the lane is gone
            raise RuntimeError("no lane")

        rig.app._barge_spawn = refuse
        rig.onset()
        rig.transcript("hm")
        assert rig.stops() >= 1
        assert rig.status()["failures_by_code"] == {barge_module.BARGE_DECISION_FAILED: 1}
        assert rig.wait_turns(1)

    def test_a_bound_that_cannot_start_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))

        def no_timer(delay: float, job: Any) -> None:
            del delay, job  # the timer cannot start
            raise RuntimeError("no threads left")

        rig.app._barge_timer = no_timer
        rig.onset()
        assert rig.stops() >= 1
        assert rig.app._barge_hold is None
        assert barge_module.BARGE_DECISION_FAILED in rig.h.ledger_codes()

    def test_a_pause_that_fails_is_recorded_and_nothing_raises(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.endpoint.fail_pause = True
        rig.onset()
        rig.fire(ONSET)
        rig.transcript("hm")
        assert "app-turn-failed" in rig.h.ledger_codes()


class TestAfterClose:
    def test_bounds_and_decisions_do_nothing_after_close(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.9))
        jobs: list[Any] = []
        rig.app._barge_spawn = jobs.append
        rig.onset("a")
        rig.onset("b")
        rig.transcript("stop", item="a")
        rig.app.close(deadline=2.0)
        stops = rig.endpoint.stopped_playback
        jobs[0]()
        rig.fire(ONSET)
        assert rig.endpoint.stopped_playback == stops
        assert rig.endpoint.paused == 0


class TestAReplyStillBeingGenerated:
    """Item 4: an onset while the reply is generated no longer supersedes it at once."""

    def _thinking(self, harness: Any, probability: float) -> tuple[Rig, threading.Event, Any]:
        released, arrived = threading.Event(), threading.Event()

        def slow(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            if released.is_set() or not any("weather" in str(m) for m in messages):
                return ModelResponse(content=REPLY)
            arrived.set()
            released.wait(timeout=10)
            return ModelResponse(content=REPLY)

        rig = Rig(harness, decider=FakeDecider(probability=probability), complete=slow)
        rig.endpoint.stop_playback()  # her last reply has finished sounding
        rig.played_before = len(rig.endpoint.played)  # type: ignore[attr-defined]
        thread = threading.Thread(target=lambda: rig.app.run_turn("the weather?"), daemon=True)
        thread.start()
        assert arrived.wait(timeout=10)
        return rig, released, thread

    def test_words_not_for_her_leave_the_reply_alone(self, harness: Any) -> None:
        rig, released, thread = self._thinking(harness, 0.1)
        rig.onset()
        assert rig.status()["onsets_while_generating"] == 1
        rig.transcript("pass the salt")
        released.set()
        thread.join(timeout=10)
        assert rig.app.status()["turns"]["superseded"] == 0
        assert len(rig.endpoint.played) > rig.played_before  # type: ignore[attr-defined]

    def test_a_barge_in_supersedes_the_reply(self, harness: Any) -> None:
        rig, released, thread = self._thinking(harness, 0.9)
        rig.onset()
        rig.transcript("no, forget it")
        released.set()
        thread.join(timeout=10)
        assert rig.app.status()["turns"]["superseded"] == 1

    def test_a_sustained_segment_holds_the_reply_until_decided(self, harness: Any) -> None:
        rig, released, thread = self._thinking(harness, 0.1)
        rig.onset()
        rig.fire(ONSET)
        released.set()
        time.sleep(0.4)
        assert len(rig.endpoint.played) == rig.played_before  # type: ignore[attr-defined]
        rig.stopped()
        rig.transcript("")
        thread.join(timeout=10)
        assert len(rig.endpoint.played) > rig.played_before  # type: ignore[attr-defined]
        assert rig.app.status()["turns"]["superseded"] == 0
