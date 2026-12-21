"""Shared fakes, helpers and fixtures of the ``test_daemon_run_claims`` test parts."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional

from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.decider import DeciderAnswer, DeciderClient
from embodiment.runs import claims as claims_module
from embodiment.runs import replies as replies_module
from tests import test_daemon_app as base
from tests import test_daemon_mesh as mesh_base
from tests import test_daemon_runs as runs_base
from tests.runs_fakes import FakeCore
from tests.test_daemon_app import FakeEndpoint

harness = base.harness


ircd = mesh_base.ircd


C = claims_module


CLAIM = "I started a run to fix the failing tests."


TYPED = "fix the failing tests please"


HEBREW = replies_module.CLAIM_CORRECTION["he"]  # the built-in persona speaks Hebrew


REPLY = "reply"


class Decider:
    """The gateway's decider, faked for every question it is asked: the gate's two and the
    check's one. *claims* is the check's probability; *gate* blocks answers until set."""

    def __init__(
        self, claims: float = 0.95, code: str = "", gate: Optional[threading.Event] = None
    ) -> None:
        self.claims, self.code, self.gate = claims, code, gate
        self.requests: list[dict[str, Any]] = []
        self.domain = "general"

    def ask(self, state: str, questions: dict[str, str]) -> DeciderAnswer:
        self.requests.append(DeciderClient.request_body(state, questions))
        if self.gate is not None:
            self.gate.wait(5.0)
        if self.code:
            return DeciderAnswer(code=self.code, latency_s=0.01)
        values = {name: 0.95 for name in questions}
        if C.CLAIMS in values:
            values[C.CLAIMS] = self.claims
        return DeciderAnswer(probabilities=values, latency_s=0.3)

    def claim_requests(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if C.CLAIMS in r["questions"]]


def _says(text: str) -> ModelResponse:
    return ModelResponse(content=text)


def _call(name: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(
        content="", tool_calls=[ToolCall(id=f"call-{name}", name=name, arguments=arguments)]
    )


def _built(
    harness: Any,
    tmp_path: Path,
    *steps: Any,
    on: bool = True,
    lane: bool = True,
    decider: Optional[Decider] = None,
    core: Optional[FakeCore] = None,
    **lanes: Any,
) -> Any:
    decider = decider or Decider()
    script = runs_base.Script(*steps)
    runs = runs_base._lane(tmp_path, core or FakeCore(), decider=decider) if lane else None
    h = harness(
        complete=script,
        config=AppConfig(poll_interval_s=0.01, run_claim_check=on),
        lanes=app_module.AppLanes(
            recall_spawn=base._sync_spawn, probe_spawn=lambda job: None, runs=runs, **lanes
        ),
    )
    h.app.attach_ear("host", FakeEndpoint())
    h.clear()
    h.decider, h.script = decider, script
    return h


def _drain(h: Any) -> None:
    claims = h.app._run_claims
    while claims.waiting():
        claims.pump()


def _corrections(h: Any) -> list[dict[str, Any]]:
    return [e.data for e in h.events(REPLY) if e.data.get(C.CORRECTION_FIELD)]


def _turns(h: Any) -> list[dict[str, Any]]:
    conversation = str(h.app._session.session_id)
    return h.app._history().conversation(conversation)["turns"]


def _status(h: Any) -> dict[str, Any]:
    return h.app.status()["run_claims"]


def _correction(conversation: str) -> Any:
    return C.Correction(conversation, "ref-1", HEBREW, HEBREW_LATE)


# ── the correction names the reply it corrects (review finding 2) ──────────────────

LATER = "It is sunny today."


LATER_ASK = "and the weather?"


HEBREW_LATE = replies_module.claim_correction("he", late=True)


class ByReply(Decider):
    """A claim for :data:`CLAIM` only; every other reply is clear."""

    def ask(self, state: str, questions: dict[str, str]) -> DeciderAnswer:
        answer = super().ask(state, questions)
        if C.CLAIMS in questions and json_text(CLAIM) not in state:
            return DeciderAnswer(probabilities={C.CLAIMS: 0.05}, latency_s=0.3)
        return answer


def json_text(text: str) -> str:
    import json

    return json.dumps(text, ensure_ascii=False)


def _assistant_rows(h: Any) -> list[dict[str, Any]]:
    return [t for t in _turns(h) if t["role"] == "assistant"]
