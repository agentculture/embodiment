"""The runs lane: restart, follow, thread, cancel, status (split from ``test_runs_lane.py``)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import TurnRef
from tests import runs_fakes
from tests._runs_lane_support import (
    CONV,
    TASK,
    TURN,
    make,
    submitted,
)
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore

# ── a crash and a restart ───────────────────────────────────────────────────────────


class TestRestart:
    def _planned(self, tmp_path: Path) -> str:
        """What a daemon killed between the key's write and the answer left behind."""
        book = book_module.RunBook(tmp_path / book_module.RUNS_NAME)
        request = {"task": TASK, "repo": REPO, "harness": HARNESS, "turn": "voice-1"}
        return book.plan(CONV, "gwen-killed", request).run.key

    def test_a_submit_that_reached_the_core_leaves_one_run(self, tmp_path: Path) -> None:
        key = self._planned(tmp_path)
        core = FakeCore()
        core.receive(key, agent_id=AGENT)  # the first send arrived; its answer was lost
        lane, _ = make(tmp_path, core)
        lane.round()
        assert len(core.runs) == 1
        (run,) = lane.book.unfinished()
        assert run.key == key
        assert core.submits[0]["idempotency_key"] == key

    def test_a_submit_that_never_arrived_is_sent_once(self, tmp_path: Path) -> None:
        key = self._planned(tmp_path)
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        lane.round()
        lane.round()
        assert len(core.runs) == 1
        assert [s["task"] for s in core.submits] == [TASK]
        assert lane.book.by_key(key).state == book_module.ACTIVE
        assert hooks.secrets == list(core.tokens.values())

    def test_a_resend_the_core_refuses_is_abandoned(self, tmp_path: Path) -> None:
        self._planned(tmp_path)
        core = FakeCore()
        core.refuse = "denied"
        lane, hooks = make(tmp_path, core)
        lane.round()
        assert lane.book.pending_submits() == []
        assert hooks.codes() == [lane_module.DEGRADED_RESEND_REFUSED]

    def test_attaches_again_from_the_stored_cursor(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.event(run_id, 2, "run.output", channel="text", text="hi"))
        lane.round()
        assert lane.book.get(run_id).cursor == "2"
        core.add(run_id, runs_fakes.state(run_id, 3, "succeeded"))
        again, hooks = make(tmp_path, core)  # a new daemon over the same book
        core.reads.clear()
        again.round()
        assert core.reads[0] == (run_id, 2)
        assert [a["run_id"] for a in hooks.kinds("arrival")] == [run_id]

    def test_start_puts_the_stored_tokens_in_the_scrub_set(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        again, hooks = make(tmp_path, core, poll_s=0.01)
        again.start()
        try:
            assert hooks.secrets[0] == core.tokens[run_id]
        finally:
            assert again.stop(2.0)


# ── following runs ──────────────────────────────────────────────────────────────────


class TestFollow:
    @pytest.mark.parametrize(
        ("events", "level", "kind", "state"),
        [
            ([("state", "succeeded")], arrivals_module.NORMAL, "done", book_module.SUCCEEDED),
            ([("state", "failed")], arrivals_module.NORMAL, "failed", book_module.FAILED),
            ([("question", "which colour?")], arrivals_module.URGENT, "question", None),
        ],
    )
    def test_an_end_a_failure_and_a_question_are_one_arrival_each(
        self, tmp_path: Path, events: list[Any], level: str, kind: str, state: Any
    ) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = submitted(lane, core)
        what, value = events[0]
        made = (
            runs_fakes.state(run_id, 2, value)
            if what == "state"
            else runs_fakes.question(run_id, 2, value, "red", "blue")
        )
        core.add(run_id, made)
        lane.round()
        (arrival,) = lane.arrivals.list()
        assert (arrival["level"], arrival["kind"], arrival["origin"]) == (level, kind, "run")
        assert arrival["arrival_id"] == f"run:{run_id}:2"
        assert arrival["conversation_id"] == CONV
        (published,) = hooks.kinds("arrival")
        assert published["id"] == arrival["arrival_id"]
        assert [r["state"] for r in hooks.kinds("run")] == ["started", kind]
        expected = state or book_module.ACTIVE
        assert lane.book.get(run_id).state == expected

    def test_a_question_carries_its_text_and_choices(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.question(run_id, 2, "which colour?", "red", "blue"))
        lane.round()
        (arrival,) = lane.arrivals.list()
        assert arrival["text"] == "which colour? (choices: red, blue)"

    def test_a_clean_end_carries_the_final_message(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.state(run_id, 2, "succeeded"))
        lane.round()
        assert lane.arrivals.list()[0]["text"] == core.final_message

    def test_a_cancel_is_a_quiet_end(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.state(run_id, 2, "cancelled", "the operator said stop"))
        lane.round()
        (arrival,) = lane.arrivals.list()
        assert arrival["level"] == arrivals_module.QUIET
        assert lane.book.get(run_id).state == book_module.CANCELLED

    def test_a_replayed_event_is_no_second_arrival(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.question(run_id, 2, "which colour?"))
        lane.round()
        lane.book.record_cursor(run_id, "1")  # as if the cursor's write was lost in a crash
        lane.round()
        assert len(lane.arrivals.list()) == 1
        assert len(hooks.kinds("arrival")) == 1

    def test_output_events_make_no_arrival(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = submitted(lane, core)
        outputs = [
            runs_fakes.event(run_id, n, "run.output", channel="text", text="x")
            for n in range(2, 80)
        ]
        core.add(run_id, *outputs)
        lane.round()
        assert lane.arrivals.list() == []
        assert lane.book.get(run_id).cursor == "79"

    def test_a_finished_run_is_not_read_again(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.state(run_id, 2, "succeeded"))
        lane.round()
        core.reads.clear()
        lane.round()
        assert core.reads == []

    def test_a_run_the_core_removed_is_gone_not_failed(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = submitted(lane, core)
        del core.runs[run_id]
        lane.round()
        lane.round()
        assert [r["state"] for r in hooks.kinds("run")] == ["started", "gone"]
        assert lane.book.get(run_id).state == book_module.GONE
        assert hooks.codes() == [lane_module.DEGRADED_RUN_GONE]

    def test_a_gap_is_recorded_and_read_past(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.add(run_id, runs_fakes.state(run_id, 5, "succeeded"))
        lane.round()
        assert hooks.codes() == [lane_module.DEGRADED_EVENT_GAP]
        lane.round()
        assert lane.book.get(run_id).state == book_module.SUCCEEDED


# ── the thread ──────────────────────────────────────────────────────────────────────


class TestThread:
    def test_a_core_that_is_down_is_one_degradation_and_a_pause(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core, poll_s=0.01, retry_s=0.2)
        submitted(lane, core)
        core.down = True
        calls: list[float] = []
        inner = core.read_events

        def counting(*args: Any, **kwargs: Any) -> Any:
            calls.append(time.monotonic())
            return inner(*args, **kwargs)

        core.read_events = counting  # type: ignore[method-assign]
        lane.start()
        time.sleep(0.5)
        assert lane.stop(2.0)
        assert hooks.codes() == [lane_module.DEGRADED_CORE_DOWN]
        assert len(calls) <= 4  # paused between tries, never a busy loop
        assert lane.status()["core"] == "down"

    def test_stops_within_the_deadline(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core, poll_s=30.0)
        lane.start()
        time.sleep(0.05)
        started = time.monotonic()
        assert lane.stop(1.0)
        assert time.monotonic() - started < 1.0

    def test_a_fault_pauses_the_lane_and_is_recorded_once(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core, poll_s=0.01, retry_s=0.05)
        lane.round = lambda: (_ for _ in ()).throw(KeyError("x"))  # type: ignore[method-assign]
        lane.start()
        time.sleep(0.3)
        assert lane.stop(2.0)
        assert hooks.codes() == [lane_module.DEGRADED_LANE_FAULT]  # once per outage
        assert lane.status()["faults"] >= 1


# ── stop ────────────────────────────────────────────────────────────────────────────


class TestCancel:
    def test_cancels_this_conversations_run_with_its_token(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        answer = lane.cancel(None, TURN)
        assert answer.startswith(f"{lane_module.CANCEL_SENT} (run_id: {run_id})")
        (sent,) = core.cancels
        assert sent["run_token"] == core.tokens[run_id]
        assert "without_token" not in sent
        assert core.tokens[run_id] not in answer

    def test_a_run_without_its_token_is_cancelled_as_the_socket_owner(self, tmp_path: Path) -> None:
        key = TestRestart()._planned(tmp_path)
        core = FakeCore()
        core.receive(key, agent_id=AGENT)
        lane, _ = make(tmp_path, core)
        lane.round()  # the resend is a replay: no token comes back
        lane.cancel(None, TURN)
        (sent,) = core.cancels
        assert sent["without_token"] is True

    def test_no_unfinished_run_is_a_refusal_and_nothing_is_sent(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        other = TurnRef("conv-2", "typed-1", "stop")
        submitted(lane, core)
        assert lane.cancel(None, other).startswith(lane_module.REFUSE_NO_RUN)
        assert core.cancels == []

    def test_a_core_that_is_down_is_a_refusal(self, tmp_path: Path) -> None:
        """Not ``run-refused-by-core``: the core did not answer, so it refused nothing
        (review of t18, finding 2)."""
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        submitted(lane, core)
        core.down = True
        assert lane.cancel(None, TURN).startswith(lane_module.REFUSE_UNAVAILABLE)
        assert hooks.codes() == [lane_module.DEGRADED_CANCEL]

    def test_a_core_that_refuses_the_stop_is_refused_by_core(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        run_id = submitted(lane, core)
        core.tokens[run_id] = "-".join(("other", "t0ken"))  # the core holds another token
        assert lane.cancel(None, TURN).startswith(f"{lane_module.REFUSE_CORE} (denied)")
        assert hooks.codes() == [lane_module.DEGRADED_CANCEL]


class TestStatus:
    def test_counts_by_state_and_never_a_token(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        run_id = submitted(lane, core)
        status = lane.status()
        assert status["enabled"] is True
        assert status["runs"][book_module.ACTIVE] == 1
        assert status["submits"] == 1
        assert core.tokens[run_id] not in json.dumps(status)

    def test_off_says_why(self) -> None:
        off = lane_module.off_status(RunsConfig(error="runs-config-incomplete"))
        assert off == {"enabled": False, "error": "runs-config-incomplete"}
