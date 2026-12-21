"""The runs lane against a fake core (D5 t15; c7, h4, c22, h13, c56, h43, obligation o2).

Submit: the key is on disk before the submit is sent, the run id comes back within the
deadline or a declared refusal does, and a core that does not answer is one degradation.
Follow: an end, a question and a failure each become one arrival; a replayed event none;
a restart attaches from the stored cursor and resends what a crash left planned.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from tests._runs_lane_support import (
    CONV,
    TASK,
    TURN,
    make,
)
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore

# ── submit ──────────────────────────────────────────────────────────────────────────


class TestSubmit:
    def test_the_deadline_is_two_seconds(self) -> None:
        assert lane_module.SUBMIT_DEADLINE_S == pytest.approx(2.0)

    def test_returns_the_run_id_and_one_sentence(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        (run_id,) = core.runs
        assert answer.startswith(f"{lane_module.STARTED} (run_id: {run_id}):")
        assert answer.count(". ") <= 1  # one sentence to say, beside the id
        assert hooks.codes() == []
        assert lane.book.get(run_id).state == book_module.ACTIVE

    def test_the_key_is_on_disk_before_the_submit_is_sent(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        seen: list[dict[str, Any]] = []
        inner = core.submit

        def looking(*args: Any, **kwargs: Any) -> Any:
            seen.append(json.loads((tmp_path / book_module.RUNS_NAME).read_text())["runs"])
            return inner(*args, **kwargs)

        core.submit = looking  # type: ignore[method-assign]
        lane.submit(TASK, REPO, HARNESS, TURN)
        (on_disk,) = seen
        key = core.submits[0]["idempotency_key"]
        assert on_disk[key]["state"] == book_module.PLANNED

    def test_sends_the_caller_reference_and_the_configured_agent(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, _ = make(tmp_path, core)
        lane.submit(TASK, REPO, HARNESS, TURN)
        (sent,) = core.submits
        assert sent["caller_ref"] == {
            "scheme": "embodiment",
            "values": {"conversation": CONV, "turn": "voice-1"},
        }
        assert (sent["agent_id"], sent["repo"], sent["harness"]) == (AGENT, REPO, HARNESS)

    def test_the_token_joins_the_scrub_set_and_stays_out_of_every_value(
        self, tmp_path: Path
    ) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        (token,) = core.tokens.values()
        assert hooks.secrets == [token]
        assert token not in answer
        assert token not in json.dumps(hooks.published)
        assert token not in json.dumps(hooks.logged)
        assert token not in json.dumps(lane.status())

    def test_a_refusal_from_the_core_is_a_value_and_one_degradation(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.refuse = "denied"
        lane, hooks = make(tmp_path, core)
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        assert answer.startswith(f"{lane_module.REFUSE_CORE} (denied)")
        assert hooks.codes() == [lane_module.DEGRADED_SUBMIT_REFUSED]
        assert lane.book.pending_submits() == []
        assert "not on the allow-list" not in json.dumps(hooks.recorded)

    def test_a_core_that_is_down_is_a_refusal_and_one_degradation(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.down = True
        lane, hooks = make(tmp_path, core)
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        assert answer.startswith(lane_module.REFUSE_UNAVAILABLE)
        assert hooks.codes() == [lane_module.DEGRADED_SUBMIT_UNAVAILABLE]
        assert lane.status()["submit_refusals"] == 1

    def test_a_core_that_never_answers_returns_within_the_deadline(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        lane, hooks = make(tmp_path, core, submit_deadline=0.3)
        started = time.monotonic()
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        elapsed = time.monotonic() - started
        core.hold.set()
        assert elapsed < 0.3 + 0.5
        assert answer.startswith(lane_module.REFUSE_TIMEOUT)
        assert hooks.codes() == [lane_module.DEGRADED_SUBMIT_TIMEOUT]
        assert lane.status()["last_submit_s"] >= 0.3

    def test_a_late_answer_keeps_the_run_so_it_can_be_stopped(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        lane, hooks = make(tmp_path, core, submit_deadline=0.1)
        lane.submit(TASK, REPO, HARNESS, TURN)
        core.hold.set()
        deadline = time.monotonic() + 5
        while lane.status()["late_submits"] < 1 and time.monotonic() < deadline:
            time.sleep(0.01)  # the count comes last, after the run is kept
        (run,) = lane.book.unfinished()
        assert lane.book.token(run.run_id) == core.tokens[run.run_id]
        assert lane.status()["late_submits"] == 1
        assert hooks.secrets == [core.tokens[run.run_id]]

    def test_a_late_failure_abandons_the_plan_and_nothing_is_resent(self, tmp_path: Path) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        lane, _ = make(tmp_path, core, submit_deadline=0.1)
        lane.submit(TASK, REPO, HARNESS, TURN)
        core.down = True
        core.hold.set()
        deadline = time.monotonic() + 5
        while lane.book.pending_submits() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert lane.book.pending_submits() == []
        core.down = False
        lane.round()
        assert len(core.submits) == 1

    def test_an_unwritable_book_sends_nothing(self, tmp_path: Path) -> None:
        core = FakeCore()
        lane, hooks = make(tmp_path, core)
        blocked = tmp_path / "blocked"
        blocked.write_text("a file, not a directory")
        lane.book = book_module.RunBook(blocked / book_module.RUNS_NAME)
        answer = lane.submit(TASK, REPO, HARNESS, TURN)
        assert answer.startswith(lane_module.REFUSE_BOOK)
        assert core.submits == []
        assert hooks.codes() == [lane_module.DEGRADED_BOOK]
