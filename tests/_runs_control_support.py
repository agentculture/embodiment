"""Shared helpers of the ``test_runs_control`` parts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals.store import ORIGIN_RUN
from embodiment.runs.control import RunControl
from tests.runs_fakes import FakeCore, build_lane, start

UNKNOWN_RUN = "thor-gwen.run.9999"


CONVERSATION = "conv-1"


PAGE_KEY = "page-key-1"


QUESTION = "Which colour?"


class World:
    """One lane, its fake core and its controls."""

    def __init__(self, tmp_path: Path) -> None:
        self.core = FakeCore()
        self.lane = build_lane(tmp_path, self.core)
        self.control = RunControl(self.lane, self.lane.arrivals)
        self.seen_results: list[Any] = []

    def run(self, conversation: str = CONVERSATION) -> str:
        return start(self.lane, conversation)

    def token(self, run_id: str) -> str:
        return self.core.tokens[run_id]

    def keep(self, result: Any) -> Any:
        """Every result goes through here, so the token scan sees them all."""
        self.seen_results.append(result)
        return result

    def everything_said(self) -> str:
        return json.dumps(self.seen_results, default=str)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _arrive(world: World, name: str, run_id: str | None = None) -> str:
    world.lane.arrivals.add(
        name, "normal", "run", f"text of {name}", 1_799_999_999.0, run_id=run_id, origin=ORIGIN_RUN
    )
    return name
