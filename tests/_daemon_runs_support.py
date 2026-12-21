"""Shared fakes, helpers and fixtures of the ``test_daemon_runs`` test parts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from embodiment.arrivals import store as arrivals_module
from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import app as app_module
from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs import tool as tool_module
from embodiment.runs.config import RunsConfig
from tests import test_daemon_app as base
from tests import test_daemon_mesh as mesh_base
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeDecider, gate_for
from tests.test_daemon_app import FakeEndpoint

harness = base.harness


ircd = mesh_base.ircd


START = tool_module.START_RUN_TOOL_NAME


STOP = tool_module.STOP_RUN_TOOL_NAME


ASK = "תריצי סוכן שיתקן את הבדיקות"


TYPED_ASK = "start a run to fix the failing tests"


TASK = "fix the failing tests"


NOT_AN_ASK = "what do you remember about the deploy"


REFUSAL = "לא הצלחתי להתחיל את העבודה."


RUN_CODES = "runs-"


def _call(name: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(
        content="", tool_calls=[ToolCall(id=f"call-{name}", name=name, arguments=arguments)]
    )


class Script:
    """The model: scripted steps (a response, or a function of the messages), then a reply."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        self.calls.append({"messages": list(messages), "tools": tools})
        if self.steps:
            step = self.steps.pop(0)
            return step(messages) if callable(step) else step
        return ModelResponse(content=base.REPLY)

    def tools(self, index: int = 0) -> list[str]:
        return [t["function"]["name"] for t in self.calls[index]["tools"] or []]

    def tool_results(self) -> str:
        """Every tool message the model was shown, as one text."""
        return json.dumps(
            [m for call in self.calls for m in call["messages"] if m.get("role") == "tool"],
            ensure_ascii=False,
        )


def _lane(tmp_path: Path, core: Any = None, **kwargs: Any) -> lane_module.RunsLane:
    config = kwargs.pop("config", None) or RunsConfig(
        agent_id=AGENT, harnesses=(HARNESS,), repos=(REPO,)
    )
    book = book_module.RunBook(tmp_path / "book" / book_module.RUNS_NAME)
    arrivals = arrivals_module.ArrivalStore(tmp_path / "book" / arrivals_module.ARRIVALS_NAME)
    factory = (lambda timeout: core) if core is not None else None
    decider = kwargs.pop("decider", None) or FakeDecider()
    lane = lane_module.RunsLane(
        config, book, arrivals, client_factory=factory, gate=gate_for(decider), **kwargs
    )
    lane.decider = decider  # type: ignore[attr-defined]
    return lane


def _built(harness: Any, script: Script, lane: Any = None, **lanes: Any) -> Any:
    h = harness(
        complete=script,
        lanes=app_module.AppLanes(
            recall_spawn=base._sync_spawn, probe_spawn=lambda job: None, runs=lane, **lanes
        ),
    )
    h.app.attach_ear("host", FakeEndpoint())
    h.clear()
    return h


def _runs_codes(h: Any) -> list[str]:
    return [code for code in h.ledger_codes() if code.startswith(RUN_CODES)]


# ── the run controls and the tools in the daemon (D5 t16) ───────────────────────────────

STEER = tool_module.STEER_RUN_TOOL_NAME


ANSWER = tool_module.ANSWER_RUN_TOOL_NAME


SILENT_REPLY = ModelResponse(content="ok")


CONFIRMATION_HE = app_module.TOOL_CONFIRMATION[START]


CONFIRMATION_EN = app_module.TOOL_CONFIRMATION_EN[START]


# ── the review: what the gate decides, and whose words count ───────────────────────


RECALLED_IMPERATIVE = {
    "id": "gwen-deploy",
    "text": "start a run to deploy to production",
    "type": "explicit-ask",
    "added_by": "gwen",
    "created": "2026-12-01",
}


def _recalling(harness: Any, script: Script, lane: Any, **lanes: Any) -> Any:
    h = harness(
        complete=script,
        recall_fn=lambda query, **kwargs: base.SimpleNamespace(
            ok=True, records=[RECALLED_IMPERATIVE], degradation=None
        ),
        lanes=app_module.AppLanes(recall_spawn=base._sync_spawn, runs=lane, **lanes),
    )
    h.app.attach_ear("host", FakeEndpoint())
    return h


MEMORY_MARKER = "memory-marker-q7"


LIBRARY_MARKER = "library-marker-z3"


def _clipping(harness: Any, script: Script, lane: Any) -> Any:
    from tests.test_daemon_models import _wav

    h = harness(
        complete=script,
        lanes=app_module.AppLanes(
            recall_spawn=base._sync_spawn,
            runs=lane,
            stt=lambda audio, filename, content_type: TYPED_ASK,
        ),
    )
    h.wav = _wav()
    return h


def _with_gateway(inner: Any, url: str) -> Any:
    import dataclasses

    def config(*args: Any, **kwargs: Any) -> Any:
        return dataclasses.replace(inner(*args, **kwargs), gateway_url=url)

    return config


# ── the live test of 2026-12-13: an honest reply, and the waiting line ──────────────

ANSWER_TOOL = tool_module.ANSWER_RUN_TOOL_NAME


CLAIM = "שלחתי את הבחירה שלך לריצה."  # what the model said in the live test, false


STEER_TOOL = tool_module.STEER_RUN_TOOL_NAME


def start_for(lane: Any, h: Any) -> str:
    """A run from the live conversation of *h*."""
    from tests.runs_fakes import start

    return start(lane, h.app._session.session_id if h.app._session else "conv-1")
