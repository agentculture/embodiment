"""Shared helpers of the ``test_runs_lane`` parts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import TurnRef
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore, Hooks

CONV = "conv-1"


TURN = TurnRef(CONV, "voice-1", "start a run to fix the tests")


TASK = "fix the failing tests"


CONFIG = RunsConfig(agent_id=AGENT, harnesses=(HARNESS,), repos=(REPO,))


def make(tmp_path: Path, core: FakeCore, **kwargs: Any) -> tuple[lane_module.RunsLane, Hooks]:
    book = book_module.RunBook(tmp_path / book_module.RUNS_NAME)
    arrivals = arrivals_module.ArrivalStore(tmp_path / arrivals_module.ARRIVALS_NAME)
    lane = lane_module.RunsLane(
        CONFIG, book, arrivals, client_factory=lambda timeout: core, **kwargs
    )
    hooks = Hooks()
    hooks.bind(lane)
    return lane, hooks


def submitted(lane: lane_module.RunsLane, core: FakeCore) -> str:
    answer = lane.submit(TASK, REPO, HARNESS, TURN)
    assert answer.startswith(lane_module.STARTED)
    (run_id,) = core.runs
    return run_id
