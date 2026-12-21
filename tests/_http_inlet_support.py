"""Shared fakes, helpers and fixtures for the `test_http_inlet` parts (moved verbatim)."""

from __future__ import annotations

import http.client
import json
import socket
from typing import Any, Iterator, Optional

import pytest

from embodiment.http import guard as g
from embodiment.http import server as s

INSTALL = "-".join(("install", "x" * 6, "k3y"))


INLET = "-".join(("inlet", "y" * 6, "k3y"))


WRONG = "-".join(("wrong", "z" * 6, "k3y"))


LOCAL_HOST = "127.0.0.1:8823"


JSON_TYPE = "application/json"


STATUS_ROUTE = "/api/status"


def bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def request_headers(**extra: str) -> dict[str, str]:
    return {"Host": LOCAL_HOST, **extra}


def make_guard(**kwargs: Any) -> g.Guard:
    config: dict[str, Any] = {"install_secret": INSTALL, "inlet_credential": INLET}
    on_degrade = kwargs.pop("on_degrade", None)
    config.update(kwargs)
    return g.Guard(g.GuardConfig(**config), on_degrade=on_degrade)


def event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "evt-0001",
        "source": "culture-rules://workflow",
        "type": "workflow.finished",
        "text": "the nightly workflow finished",
    }
    base.update(overrides)
    return base


# ── the route, over a real socket ────────────────────────────────────────────


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class FakeStore:
    """A control that deduplicates on the event's id, as the store behind it will."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stored: dict[str, dict[str, Any]] = {}

    def __call__(self, incoming: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(incoming)
        if incoming["id"] in self.stored:
            return {"ok": True, "outcome": "duplicate"}
        self.stored[incoming["id"]] = incoming
        return {"ok": True, "outcome": "accepted"}


class Rig:
    def __init__(self, server: s.DashboardServer, port: int) -> None:
        self.server = server
        self.port = port

    def send(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        *,
        credential: Optional[str] = INLET,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, dict[str, Any]]:
        sent = {"Host": f"127.0.0.1:{self.port}", "Content-Type": JSON_TYPE}
        if credential is not None:
            sent.update(bearer(credential))
        sent.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            raw = response.read()
        finally:
            conn.close()
        return response.status, json.loads(raw) if raw else {}

    def post_event(self, payload: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        return self.send("POST", s.INLET_ROUTE, json.dumps(payload).encode(), **kwargs)


def start(controls: s.Controls, **overrides: Any) -> Rig:
    port = free_port()
    guard = g.Guard(g.GuardConfig(install_secret=INSTALL, inlet_credential=INLET))
    config = s.ServerConfig(bind="127.0.0.1", port=port, dist_dir=None, **overrides)
    server = s.DashboardServer(config=config, guard=guard, controls=controls)
    server.start()
    return Rig(server, port)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def rig(store: FakeStore) -> Iterator[Rig]:
    built = start(s.Controls(event_inlet=store))
    try:
        yield built
    finally:
        built.server.shutdown(2.0)
