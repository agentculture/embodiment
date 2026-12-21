"""Shared fakes, helpers and fixtures of the ``test_daemon_models`` test parts."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment import voice_latency as vl
from embodiment.capabilities import ChatRole, Snapshot
from embodiment.daemon import app as app_module
from embodiment.daemon.state import SESSIONS_DIRNAME, DaemonState
from tests import test_daemon_app as base
from tests.test_daemon_app import REPLY

harness = base.harness


TYPED = "מה שלומך?"


SENSES = ChatRole(role="senses", model="nvidia/Gemma-4-26B-A4B-NVFP4", ready=True, host="local")


WORKER = ChatRole(role="worker", model="nvidia/Qwen3.6-35B-A3B-NVFP4", ready=True, host="thor")


class FakeCapabilities:
    """The poller's surface: a fixed snapshot, start/stop counted."""

    def __init__(self, roles: tuple = (SENSES, WORKER)) -> None:
        self.roles = roles
        self.started = 0
        self.stopped = 0

    def snapshot(self) -> Snapshot:
        return Snapshot(roles=self.roles, age=1.0, stale=False)

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


class Gateway:
    """``urlopen`` replaced: every chat request is kept (body + timeout) and answered."""

    def __init__(self, reply: str = REPLY) -> None:
        self.reply = reply
        self.requests: list[dict[str, Any]] = []
        self.fail: Optional[BaseException] = None

    def __call__(self, request: Any, timeout: float = 0) -> Any:
        body = json.loads(request.data.decode("utf-8"))
        self.requests.append({"body": body, "timeout": timeout, "url": request.full_url})
        if self.fail is not None:
            raise self.fail
        payload = json.dumps(
            {"choices": [{"message": {"content": self.reply}}], "usage": {}}
        ).encode("utf-8")

        class Response:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def read(self, *args: Any) -> bytes:
                return payload

        return Response()

    def models(self) -> list[str]:
        return [r["body"]["model"] for r in self.requests]

    def chat(self) -> list[dict[str, Any]]:
        """Requests that are not the session summary."""
        return [
            r
            for r in self.requests
            if r["body"]["messages"][0].get("content") != app_module.SUMMARY_PROMPT
        ]


class Spawned:
    """A ``probe_spawn`` that holds each job until the test runs it."""

    def __init__(self) -> None:
        self.jobs: list[Any] = []

    def __call__(self, job: Any) -> None:
        self.jobs.append(job)

    def run_all(self) -> None:
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            job()


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Gateway:
    fake = Gateway()
    monkeypatch.setattr(app_module.urllib.request, "urlopen", fake)
    return fake


def _wired(harness: Any, tmp_path: Path, **overrides: Any) -> Any:
    """A harness whose seam and summariser are the shipped ones, over the fake gateway."""
    config = overrides.pop("config", None) or app_module.AppConfig(
        poll_interval_s=0.01, gateway_url="http://gateway.invalid"
    )
    holder = app_module.RoleHolder(config.role, config.completion_deadline)
    spawned = overrides.pop("spawned", None) or Spawned()
    capabilities = overrides.pop("capabilities", None) or FakeCapabilities()
    lanes = app_module.AppLanes(
        recall_spawn=base._sync_spawn,
        capabilities=capabilities,
        probe_spawn=spawned,
        role_holder=holder,
        **overrides.pop("lanes_extra", {}),
    )
    h = harness(
        config=config,
        complete=app_module.gateway_seam(config, holder),
        summarise=app_module.gateway_summariser(config),
        lanes=lanes,
        **overrides,
    )
    h.spawned = spawned
    h.capabilities = capabilities
    return h


def _wav() -> bytes:
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(b"\x00\x00" * 2400)
    return buf.getvalue()


def _measure(h: Any, role: str = "worker", seconds: float = 1.5) -> float:
    for _ in range(vl.MEASURED_MIN_SAMPLES):
        assert h.app.voice_latency.add_sample(role, seconds)
    deadline = h.app.voice_latency.spoken_deadline(role)
    assert deadline is not None
    return deadline


def _assistant_records(state: DaemonState) -> list[dict[str, Any]]:
    out = []
    for path in sorted((Path(state.dir) / SESSIONS_DIRNAME).glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("role") == "assistant":
                out.append({**row, "_log": path.stem})
    return out


# ── the chosen role's refusal: its own code, one request ─────────────────────


def _http_error(status: int, body: dict[str, Any]) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://gateway.invalid/v1/chat/completions",
        status,
        "refused",
        {},  # type: ignore[arg-type]
        io.BytesIO(json.dumps(body).encode("utf-8")),
    )


UNAVAILABLE = [
    pytest.param(404, {"error": "role_infeasible"}, id="404-role_infeasible"),
    pytest.param(503, {"error": {"code": "role_unverified"}}, id="503-role_unverified"),
    pytest.param(429, {"error": "rate_limited"}, id="429"),
]
