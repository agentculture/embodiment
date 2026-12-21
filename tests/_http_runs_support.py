"""Shared fakes, helpers and fixtures for the `test_http_runs` parts (moved verbatim)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest

from embodiment.http import server as s
from embodiment.runs import control as control_module
from embodiment.runs.control import RunControl
from tests._http_server_support import Harness, build
from tests.runs_fakes import FakeCore, build_lane, start

JSON = {"Content-Type": "application/json"}


RUNS = "/api/runs"


ARRIVALS = "/api/arrivals"


SEEN = ARRIVALS + "/seen"


RUN_ONE = RUNS + "/thor-gwen.run.0001"


def steer_route(run_id: str) -> str:
    return f"{RUNS}/{run_id}/steer"


def stop_route(run_id: str) -> str:
    return f"{RUNS}/{run_id}/stop"


def answer_route(run_id: str) -> str:
    return f"{RUNS}/{run_id}/answer"


QUESTION_TEXT = "Which colour?"


ROUTES_BY_METHOD = [
    ("GET", RUNS, None),
    ("GET", RUN_ONE, None),
    ("GET", RUN_ONE + "/events", None),
    ("POST", RUN_ONE + "/steer", {"message": "go"}),
    ("POST", RUN_ONE + "/stop", {}),
    ("POST", RUN_ONE + "/answer", {"question_id": "q", "answer": "x"}),
    ("GET", ARRIVALS, None),
    ("POST", SEEN, {"ids": ["a"]}),
]


class Rig:
    """The server, the lane behind it, and the answers it gave (for the token scan)."""

    def __init__(self, tmp_path: Path, built_with: Optional[s.Controls] = None) -> None:
        self.core = FakeCore()
        self.lane = build_lane(tmp_path, self.core)
        self.control = RunControl(self.lane, self.lane.arrivals)
        controls = built_with or s.Controls(**control_module.runs_controls(self.control))
        self.built: Harness = build(controls=controls)
        self.bodies: list[str] = []

    def call(
        self, method: str, path: str, payload: Any = None, *, auth: bool = True
    ) -> tuple[int, Any]:
        body = None if payload is None else json.dumps(payload).encode()
        hdrs = self.built.headers() if auth else {}
        if body is not None:
            hdrs = {**hdrs, **JSON}
        status, raw = self.built.request(method, path, body=body, hdrs=hdrs)
        text = raw.decode()
        self.bodies.append(text)
        return status, json.loads(text) if text else None

    def run(self, conversation: str = "conv-1") -> str:
        return start(self.lane, conversation)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = Rig(tmp_path)
    try:
        yield made
    finally:
        made.built.server.shutdown(2.0)
