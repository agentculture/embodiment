"""Shared fakes, helpers and fixtures for the ``test_daemon_mesh`` parts (moved unchanged)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Optional

import pytest

from embodiment import mesh_asks
from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import app as app_module
from embodiment.daemon.state import SESSIONS_DIRNAME
from embodiment.mesh_client import MeshClient, MeshConfig
from tests import test_daemon_app as base
from tests.test_mesh_client import FakeIrcd

harness = base.harness


WAIT = 8.0


AGENT = "spark-ada"


QUESTION = "What does the culture library index nightly?"


ANSWER = "The newspaper, every night at two."


TYPED = "תשאלי את הרשת מה הספרייה מאנדקסת"


MENTION = "spark-gwen: what is the operator working on today?"


def wait_for(predicate: Callable[[], object], timeout: float = WAIT) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def _call(name: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(
        content="", tool_calls=[ToolCall(id=f"call-{name}", name=name, arguments=arguments)]
    )


class Script:
    """The model: scripted steps first, then :data:`base.REPLY`. Records every call."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        self.calls.append({"messages": messages, "tools": tools})
        if self.steps:
            step = self.steps.pop(0)
            if isinstance(step, BaseException):
                raise step
            return step
        return ModelResponse(content=base.REPLY)

    def tool_names(self, index: int = 0) -> str:
        return json.dumps(self.calls[index]["tools"] or [])


@pytest.fixture
def ircd():
    server = FakeIrcd()
    yield server
    server.stop()


def _lane(
    tmp_path: Path,
    config: MeshConfig,
    *,
    factory: Optional[Callable[..., Any]] = None,
    expiry_s: float = mesh_asks.DEFAULT_EXPIRY_S,
    **kwargs: Any,
) -> app_module.MeshLane:
    made: list[Any] = []

    def build(cfg: MeshConfig, on_message: Any) -> Any:
        client = MeshClient(cfg, on_message=on_message)
        made.append(client)
        return client

    lane = app_module.MeshLane(
        config=config,
        book=mesh_asks.AskBook(tmp_path / f"asks-{time.monotonic_ns()}.json", expiry_s=expiry_s),
        client_factory=factory or build,
        tick_s=0.02,
        **kwargs,
    )
    lane.made = made  # type: ignore[attr-defined]
    return lane


def _wired(harness: Any, lane: Any, *steps: ModelResponse, **overrides: Any) -> Any:
    script = Script(*steps)
    h = harness(
        complete=script,
        lanes=app_module.AppLanes(
            recall_spawn=base._sync_spawn, probe_spawn=lambda job: None, mesh=lane
        ),
        **overrides,
    )
    h.script = script
    return h


def _registered(h: Any) -> dict[str, Any]:
    return wait_for(lambda: h.app.status()["mesh"]["state"] == "registered" and h.app.status())


def _mesh_events(h: Any, event: Optional[str] = None) -> list[Any]:
    found = h.events(app_module.MESH_EVENT_KIND)
    return [e for e in found if event is None or e.data["event"] == event]


def _user_rows(state: Any) -> list[dict[str, Any]]:
    rows = []
    for path in sorted((Path(state.dir) / SESSIONS_DIRNAME).glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("role") == "user":
                rows.append({**row, "_log": path.stem})
    return rows


def _thread_of(ircd: FakeIrcd) -> str:
    (line,) = ircd.sent("THREAD CREATE")
    return line.split(" ")[3]


def _push_thread_answer(ircd: FakeIrcd, thread: str, text: str = ANSWER) -> None:
    ircd.push(
        f"@agentirc.io/thread={thread};msgid=m1 :{AGENT}!a@127.0.0.1 PRIVMSG #general "
        f":[thread:{thread}] {text}"
    )


def _ask_once(h: Any, ircd: FakeIrcd) -> str:
    """One typed turn whose model asks the mesh; returns the posted thread name."""
    _registered(h)
    answer = h.app.controls().chat(TYPED)
    assert answer["ok"] is True, answer
    wait_for(lambda: ircd.sent("THREAD CREATE"))
    return _thread_of(ircd)


# ── presence (embodiment#121) ────────────────────────────────────────────────


def _presence_states(ircd: FakeIrcd) -> list[str]:
    return [json.loads(line.split(" :", 1)[1])["state"] for line in ircd.sent("PRESENCE ")]


def _user_rows_all(h: Any) -> list[dict[str, Any]]:
    rows = []
    for path in sorted((Path(h.app._state.dir) / SESSIONS_DIRNAME).glob("*.jsonl")):
        rows.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    return rows


# ── plan risk r7: a 433 at reconnect is retried once ───────────────────────────


class _StubClient:
    """A MeshClient stand-in whose state the test drives; it never opens a socket."""

    def __init__(self, state: str = "registered", registrations: int = 0) -> None:
        self.state = state
        self.registrations = registrations
        self.started = 0
        self.closed = 0
        self.sent: list[tuple[str, ...]] = []

    def start(self) -> None:
        self.started += 1

    def close(self, deadline: Optional[float] = None) -> Any:
        self.closed += 1
        return None

    def servers(self) -> tuple[str, ...]:
        return ("spark",) if self.state == "registered" else ()

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "counts": {"registrations": self.registrations}}

    @property
    def degradations(self) -> tuple[Any, ...]:
        return ()

    def send(self, target: str, text: str) -> bool:
        self.sent.append(("send", target, text))
        return self.state == "registered"

    def create_thread(self, channel: str, name: str, text: str) -> bool:
        self.sent.append(("create", channel, name, text))
        return self.state == "registered"

    def reply_thread(self, channel: str, name: str, text: str) -> bool:
        self.sent.append(("reply", channel, name, text))
        return self.state == "registered"
