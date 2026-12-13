"""A fake culture-agents core for the runs lane's tests (D5 t15). Not a test module.

``FakeCore`` has the cited client's verbs (``submit``, ``show``, ``read_events``,
``result``, ``cancel``) and keeps what each call carried, so a test can say how many runs
the core holds, which key a submit sent and whether a cancel carried the run's token. A
submit with a key it already holds replays that run without a token, as the core does.
Nothing here opens a socket; a test that needs the real client uses a socket path that
does not exist (a stopped core).
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Optional

from embodiment.runs.client import CoreRefused, CoreUnavailable, Submission

AGENT = "thor-gwen"
HARNESS = "opencode"
REPO = "/srv/repos/demo"
TIME = "2026-12-13T12:00:00Z"


def make_token() -> str:
    """A stand-in token, built at run time: nothing credential-shaped in the file."""
    return "-".join(("tok", uuid.uuid4().hex))


def event(run_id: str, cursor: int, kind: str, **data: Any) -> dict[str, Any]:
    return {"run_id": run_id, "cursor": cursor, "time": TIME, "kind": kind, "data": data}


def state(run_id: str, cursor: int, to: str, reason: Optional[str] = None) -> dict[str, Any]:
    return event(run_id, cursor, "run.state", **{"from": "running", "to": to, "reason": reason})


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
                event(run_id, 1, "run.state", **{"from": None, "to": "queued", "reason": None})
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
            if item["kind"] == "run.state" and item["data"]["to"] in (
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
        return run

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
