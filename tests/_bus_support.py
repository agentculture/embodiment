"""Shared fakes, fixtures and helpers for the ``test_bus`` parts."""

from __future__ import annotations

import json
import time
from pathlib import Path

from embodiment.bus import Bus

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "events"


def _wait_until(predicate, timeout: float = 2.0, interval: float = 0.005) -> bool:
    """Poll *predicate* until it is truthy or *timeout* elapses. No blind sleeps."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class _RaisingClient:
    """A client double whose every method raises — simulates a dead broker."""

    def publish_event(self, envelope, topic, **kwargs):
        raise ConnectionError("broker unreachable")

    def close(self):
        raise RuntimeError("close also fails")


class _OkClient:
    """A client double that always reports success, and counts publishes."""

    def __init__(self):
        self.published = []
        self.closed = False

    def publish_event(self, envelope, topic, **kwargs):
        self.published.append((envelope, topic))
        return type("R", (), {"ok": True, "reason": ""})()

    def close(self):
        self.closed = True


class _FailingResultClient:
    """A client double whose publish_event returns ok=False without raising."""

    def __init__(self, reason: str = "no_conn"):
        self._reason = reason

    def publish_event(self, envelope, topic, **kwargs):
        return type("R", (), {"ok": False, "reason": self._reason})()

    def close(self):
        pass


class _SlowClient:
    """A client double whose publish_event blocks for a fixed duration.

    ``calls_started`` increments the INSTANT a call begins (before the sleep),
    so a test can wait for "a call is genuinely in flight" -- distinct from
    ``published``, which only grows once a call FINISHES. Waiting on
    ``published`` for a multi-second delay client would defeat the point of a
    bounded-wait helper; waiting on ``calls_started`` does not.
    """

    def __init__(self, delay: float = 0.5):
        self._delay = delay
        self.published = []
        self.calls_started = 0

    def publish_event(self, envelope, topic, **kwargs):
        self.calls_started += 1
        time.sleep(self._delay)
        self.published.append((envelope, topic))
        return type("R", (), {"ok": True, "reason": ""})()

    def close(self):
        pass


_ARRIVAL = {
    "id": "a1",
    "level": "normal",
    "source": "run",
    "conversation_id": "c",
    "seen": False,
    "at": 1.0,
}


def _load_fixture(kind: str) -> dict:
    return json.loads((FIXTURES_DIR / f"{kind}.json").read_text())


def _load_schema() -> dict:
    return json.loads((FIXTURES_DIR / "schema.json").read_text())


def _bus_with_ok_client(**kwargs) -> tuple[Bus, _OkClient]:
    client = _OkClient()
    return Bus(client=client, **kwargs), client
