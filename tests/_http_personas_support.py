"""Shared fakes, helpers and fixtures for the `test_http_personas` parts (moved verbatim)."""

from __future__ import annotations

import json
from typing import Any, Iterator, Optional

import pytest

from embodiment.daemon import app as app_module
from embodiment.http import server as s
from tests import test_daemon_app as base
from tests import test_daemon_models as models
from tests._http_server_support import Harness, build

harness = base.harness


PERSONA = {"id": "ada", "name": "Ada", "language": "en", "text": "otters"}


def _fake_controls(calls: list[Any]) -> s.Controls:
    def personas() -> dict[str, Any]:
        return {"personas": [{"id": "gwen", "name": "Gwen"}], "builtin_id": "gwen"}

    def create(fields: dict[str, Any]) -> dict[str, Any]:
        calls.append(("create", fields))
        return {"code": "bad_name"} if fields.get("name") == "" else {"persona": PERSONA}

    def update(pid: str, fields: dict[str, Any]) -> dict[str, Any]:
        calls.append(("update", pid, fields))
        return {"code": "builtin_read_only"} if pid == "gwen" else {"persona": PERSONA}

    def delete(pid: str) -> dict[str, Any]:
        calls.append(("delete", pid))
        return {"code": "not_found"} if pid == "nope" else {"deleted": pid}

    def models_() -> dict[str, Any]:
        return {"roles": [], "stale": False, "age_s": 1.0, "conversation_role": "senses"}

    def settings(*args: Any) -> dict[str, Any]:
        calls.append(("settings", *args))
        persona = args[1]
        return {"code": "unknown_persona"} if persona == "ghost" else {"code": None}

    def chat(message: Any, conversation: Optional[str] = None) -> dict[str, Any]:
        calls.append(("chat", message, conversation))
        return {"ok": True, "reply": "r", "sources": [], "turn_serial": 1, "code": ""}

    def clip(audio: Any, duration: Any, *rest: Any) -> dict[str, Any]:
        calls.append(("clip", len(audio), *rest))
        return {"ok": True, "transcript": "t", "reply": "r", "sources": [], "turn_serial": 1}

    def new() -> dict[str, Any]:
        calls.append(("new",))
        return {"started": True, "ended": "x"}

    return s.Controls(
        personas=personas,
        persona_create=create,
        persona_update=update,
        persona_delete=delete,
        models=models_,
        conversation_settings=settings,
        chat=chat,
        clip=clip,
        new_conversation=new,
    )


@pytest.fixture
def fake() -> Iterator[tuple[Harness, list[Any]]]:
    calls: list[Any] = []
    built = build(controls=_fake_controls(calls))
    try:
        yield built, calls
    finally:
        built.server.shutdown(2.0)


def _send(h: Harness, method: str, path: str, payload: Any = None, **hdr: Optional[str]) -> Any:
    body = None if payload is None else json.dumps(payload).encode()
    headers = h.headers(Content_Type="application/json", **hdr)
    status, raw = h.request(method, path, body=body, hdrs=headers)
    return status, json.loads(raw) if raw else {}


ROUTES = [
    ("GET", "/api/personas", None),
    ("POST", "/api/personas", {"name": "Ada"}),
    ("PUT", "/api/personas/ada", {"name": "Ada"}),
    ("DELETE", "/api/personas/ada", None),
    ("GET", "/api/models", None),
]


# ── against a real DaemonApp ─────────────────────────────────────────────────


@pytest.fixture
def live(
    harness: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Any, Harness]]:
    gateway = models.Gateway()
    monkeypatch.setattr(app_module.urllib.request, "urlopen", gateway)
    h = models._wired(harness, tmp_path)
    built = build(controls=h.app.controls())
    try:
        yield h, built
    finally:
        built.server.shutdown(2.0)
