"""Shared helpers of the ``test_runs_lane_review`` parts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import TurnRef
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore, Hooks, run_id_of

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
    return run_id_of(answer)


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
