"""A fake culture-agents core for the runs lane's tests (D5 t15). Not a test module.

``FakeCore`` has the cited client's verbs (``submit``, ``show``, ``read_events``,
``result``, ``cancel``) and keeps what each call carried, so a test can say how many runs
the core holds, which key a submit sent and whether a cancel carried the run's token. A
submit with a key it already holds replays that run without a token, as the core does.
Nothing here opens a socket; a test that needs the real client uses a socket path that
does not exist (a stopped core).
"""

from __future__ import annotations

import itertools
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs import lane as lane_module
from embodiment.runs.client import CoreRefused, CoreUnavailable, Submission
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import TurnRef

AGENT = "thor-gwen"
HARNESS = "opencode"
REPO = "/srv/repos/demo"
TIME = "2026-12-13T12:00:00Z"
RUN_STATE_KIND = "run.state"


def make_token() -> str:
    """A stand-in token, built at run time: nothing credential-shaped in the file."""
    return "-".join(("tok", uuid.uuid4().hex))


def event(run_id: str, cursor: int, kind: str, **data: Any) -> dict[str, Any]:
    return {"run_id": run_id, "cursor": cursor, "time": TIME, "kind": kind, "data": data}


def state(run_id: str, cursor: int, to: str, reason: Optional[str] = None) -> dict[str, Any]:
    return event(run_id, cursor, RUN_STATE_KIND, **{"from": "running", "to": to, "reason": reason})


def question(run_id: str, cursor: int, text: str, *labels: str) -> dict[str, Any]:
    choices = [{"id": f"c{i}", "label": label} for i, label in enumerate(labels, 1)]
    body = {
        "id": f"{run_id}.qst.1",
        "kind": "question",
        "text": text,
        "choices": choices,
        "free_text": not choices,
        "multiple": False,
        "answer_by": TIME,
    }
    return event(run_id, cursor, "run.question", question=body)


class FakeCore:
    """The core's answers, in memory. ``down`` makes every call ``CoreUnavailable``."""

    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.by_key: dict[str, str] = {}
        self.tokens: dict[str, str] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.submits: list[dict[str, Any]] = []
        self.cancels: list[dict[str, Any]] = []
        self.steers: list[dict[str, Any]] = []
        self.answers: list[dict[str, Any]] = []
        self.questions: dict[str, list[dict[str, Any]]] = {}
        self.reads: list[tuple[str, int]] = []
        self.down = False
        self.refuse: Optional[str] = None
        self.hold: Optional[threading.Event] = None
        self.final_message = "The tests pass now."
        self._lock = threading.Lock()

    def _check(self) -> None:
        if self.down:
            raise CoreUnavailable("/nowhere/core.sock", "no such socket (is the core running?)")

    def receive(self, key: str, **body: Any) -> str:
        """The core takes a submit (the part a crash cannot undo): the run id."""
        with self._lock:
            if key in self.by_key:
                return self.by_key[key]
            run_id = f"thor-gwen.run.{len(self.runs) + 1:04d}"
            self.by_key[key] = run_id
            self.tokens[run_id] = make_token()
            self.runs[run_id] = {"id": run_id, "state": "queued", "terminal": False, **body}
            self.events[run_id] = [
                event(run_id, 1, RUN_STATE_KIND, **{"from": None, "to": "queued", "reason": None})
            ]
            return run_id

    def submit(
        self, agent_id: str, harness: str, repo: str, task: str, **kwargs: Any
    ) -> Submission:
        self._check()
        key = kwargs["idempotency_key"]
        self.submits.append(
            {"agent_id": agent_id, "harness": harness, "repo": repo, "task": task, **kwargs}
        )
        replay = key in self.by_key
        run_id = self.receive(key, agent_id=agent_id)
        if self.hold is not None:
            self.hold.wait()
            self._check()
        if self.refuse is not None:
            raise CoreRefused(403, {"code": self.refuse, "message": "not on the allow-list"})
        token = None if replay else self.tokens[run_id]
        return Submission(dict(self.runs[run_id]), key, token)

    def add(self, run_id: str, *events: dict[str, Any]) -> None:
        self.events.setdefault(run_id, []).extend(events)
        for item in events:
            if item["kind"] == RUN_STATE_KIND and item["data"]["to"] in (
                "succeeded",
                "failed",
                "cancelled",
                "timed_out",
                "unanswered",
                "unknown",
            ):
                self.runs[run_id]["terminal"] = True

    def show(self, run_id: str) -> dict[str, Any]:
        self._check()
        if run_id not in self.runs:
            raise CoreRefused(404, {"code": "not_found", "message": "no such run"})
        run = dict(self.runs[run_id])
        run["cursor"] = len(self.events.get(run_id, []))
        run["pending_questions"] = list(self.questions.get(run_id, []))
        return run

    def list_runs(self, **_filters: Any) -> dict[str, Any]:
        self._check()
        return {"runs": [self.show(run_id) for run_id in self.runs]}

    def ask(self, run_id: str, number: int, text: str, *labels: str, **fields: Any) -> str:
        """The run asks a question and waits: the question's id."""
        body = question(run_id, 0, text, *labels)["data"]["question"]
        body.update(id=f"{run_id}.qst.{number}", **fields)
        self.questions.setdefault(run_id, []).append(body)
        return body["id"]

    def _authorise(self, run_id: str, run_token: Optional[str]) -> None:
        if run_token != self.tokens.get(run_id):
            raise CoreRefused(403, {"code": "denied", "message": "wrong token"})

    def steer(self, run_id: str, message: str, **kwargs: Any) -> dict[str, Any]:
        self._check()
        self.steers.append({"run_id": run_id, "message": message, **kwargs})
        self._authorise(run_id, kwargs.get("run_token"))
        replayed = any(s["idempotency_key"] == kwargs["idempotency_key"] for s in self.steers[:-1])
        return {"run": self.runs.get(run_id, {}), "replayed": replayed}

    def answer(self, run_id: str, question_id: str, **kwargs: Any) -> dict[str, Any]:
        """Answer once: a question with no answer pending is ``conflict``, as on the core."""
        self._check()
        self.answers.append({"run_id": run_id, "question_id": question_id, **kwargs})
        self._authorise(run_id, kwargs.get("run_token"))
        waiting = self.questions.get(run_id, [])
        if not any(q["id"] == question_id for q in waiting):
            raise CoreRefused(409, {"code": "conflict", "message": "no such question"})
        self.questions[run_id] = [q for q in waiting if q["id"] != question_id]
        return {"run": self.runs.get(run_id, {}), "action": {"kind": "answer", "outcome": "ok"}}

    def read_events(
        self, run_id: str, after: int = 0, limit: Optional[int] = None
    ) -> dict[str, Any]:
        self._check()
        if run_id not in self.runs:
            raise CoreRefused(404, {"code": "not_found", "message": "no such run"})
        self.reads.append((run_id, after))
        found = [e for e in self.events.get(run_id, []) if e["cursor"] > after]
        page = found[: limit or 500]
        return {
            "run_id": run_id,
            "events": page,
            "last_cursor": len(self.events[run_id]),
            "more": len(page) < len(found),
        }

    def result(self, run_id: str) -> dict[str, Any]:
        self._check()
        return {"run_id": run_id, "summary": "done", "final_message": self.final_message}

    def cancel(self, run_id: str, **kwargs: Any) -> dict[str, Any]:
        self._check()
        self.cancels.append({"run_id": run_id, **kwargs})
        token = kwargs.get("run_token")
        if token is not None and token != self.tokens.get(run_id):
            raise CoreRefused(403, {"code": "denied", "message": "wrong token"})
        return {
            "run": self.runs.get(run_id, {}),
            "action": {"kind": "cancel", "outcome": "accepted"},
        }


class Hooks:
    """What a lane hands the daemon: bus events, degradations, secrets, log lines."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.recorded: list[tuple[str, str]] = []
        self.once: list[bool] = []
        self.secrets: list[str] = []
        self.logged: list[tuple[str, dict[str, Any]]] = []

    def bind(self, lane: Any) -> Any:
        lane.bind(
            publish=lambda kind, data: self.published.append((kind, data)),
            record=self._record,
            add_secret=self.secrets.append,
            log=lambda name, **fields: self.logged.append((name, fields)),
        )
        return lane

    def _record(self, code: str, reason: str, once: bool = False) -> None:
        self.recorded.append((code, reason))
        self.once.append(once)

    def codes(self) -> list[str]:
        return [code for code, _ in self.recorded]

    def kinds(self, kind: str) -> list[dict[str, Any]]:
        return [data for k, data in self.published if k == kind]


class FakeDecider:
    """The gateway's decider, faked: answers the probabilities it holds (or a code) and keeps
    every request body it was sent. The default lets every call act."""

    def __init__(self, asked: float = 0.95, matches: float = 0.95, code: str = "") -> None:
        self.asked, self.matches, self.code = asked, matches, code
        self.requests: list[dict[str, Any]] = []
        self.domain = "general"

    def ask(self, state: str, questions: dict[str, str]) -> Any:
        from embodiment.decider import DeciderAnswer, DeciderClient

        self.requests.append(DeciderClient.request_body(state, questions))
        if self.code:
            return DeciderAnswer(code=self.code, latency_s=0.01)
        return DeciderAnswer(
            probabilities={"asked": self.asked, "matches": self.matches}, latency_s=0.05
        )

    def refuse(self) -> None:
        """The decider says the operator did not ask."""
        self.asked = 0.05


def gate_for(decider: Any) -> Any:
    from embodiment.runs.gate import RunGate

    return RunGate(decider)


def build_lane(tmp_path: Path, core: FakeCore, **kwargs: Any) -> Any:
    """A lane over a fake core, a run book and an arrivals store whose clock ticks one
    second per read, so arrivals have a fixed order. Hooks are bound to ``lane.hooks``."""
    ticks = itertools.count(1_800_000_000)
    config = RunsConfig(agent_id=AGENT, harnesses=(HARNESS,), repos=(REPO,))
    book = book_module.RunBook(tmp_path / "book" / book_module.RUNS_NAME)
    arrivals = arrivals_module.ArrivalStore(
        tmp_path / "book" / arrivals_module.ARRIVALS_NAME,
        clock=lambda: float(next(ticks)),
        max_event_age_s=10**9,
        max_arrival_age_s=10**9,
    )
    decider = kwargs.pop("decider", None) or FakeDecider()
    lane = lane_module.RunsLane(
        config,
        book,
        arrivals,
        client_factory=lambda timeout: core,
        gate=gate_for(decider),
        **kwargs,
    )
    lane.decider = decider
    lane.hooks = Hooks()
    lane.hooks.bind(lane)
    return lane


def start(lane: Any, conversation: str = "conv-1", task: str = "fix the tests") -> str:
    """Submit one run from *conversation*; its id."""
    turn = TurnRef(conversation, "typed-1", "start a run")
    answer = lane.submit(task, REPO, HARNESS, turn)
    return run_id_of(answer)


def run_id_of(result: str) -> str:
    """The run id a tool result names, from its ``(run_id: <id>)`` token."""
    import re

    found = re.search(r"\(run_id: ([^)\s]+)\)", result)
    assert found is not None, result
    return found.group(1)
