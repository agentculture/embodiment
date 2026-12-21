"""The daemon's library wiring: the live-turn gate, one access block and deviation d1."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from tests import _daemon_library_support as _support
from tests._daemon_library_support import ToolScript, _build, _call
from tests.test_daemon_app import REPLY, SPEECH

harness = _support.harness


# ── the to-do check's gate: held by the live turn; the worker bounded by close ──


class TestTheLiveTurnGate:
    def test_the_gate_is_held_while_a_typed_turn_holds_the_conversation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        seen: list[bool] = []

        class Peek(ToolScript):
            def __call__(self, messages: Any, tools: Any = None) -> ModelResponse:
                seen.append(h.app.live_turn_held())
                return super().__call__(messages, tools)

        h = _build(harness, tmp_path, complete=Peek())
        assert h.app.live_turn_held() is False
        h.app.controls().chat("golf?")
        assert seen
        assert all(seen)
        assert h.app.live_turn_held() is False

    def test_the_gate_is_held_while_the_speaker_plays(self, harness: Any, tmp_path: Path) -> None:
        h = _build(harness, tmp_path)
        h.app._ear_endpoint.sounding = True
        assert h.app.live_turn_held() is True
        h.app._ear_endpoint.sounding = False
        assert h.app.live_turn_held() is False

    def test_the_gate_is_held_during_a_voice_turn(self, harness: Any, tmp_path: Path) -> None:
        seen: list[bool] = []

        class Peek(ToolScript):
            def __call__(self, messages: Any, tools: Any = None) -> ModelResponse:
                seen.append(h.app.live_turn_held())
                return super().__call__(messages, tools)

        h = _build(harness, tmp_path, complete=Peek())
        h.app.run_turn(SPEECH)
        assert seen
        assert all(seen)


# ── carried into t13: one coherent access block, no email in status ────────────


class _CountingServer:
    def start(self) -> None:
        return None

    def shutdown(self, deadline: float) -> None:
        return None

    def status(self) -> dict[str, Any]:
        return {
            "bind": "127.0.0.1",
            "access": {"mode": "access", "admitted": 3, "refused_by_code": {"x": 1}},
        }


class TestOneAccessBlock:
    def test_status_carries_the_guard_counters_once(self, harness: Any) -> None:
        h = harness(config=AppConfig(poll_interval_s=0.01, access_mode="on"))
        h.app._server = _CountingServer()
        status = h.app.status()
        assert status["access"] == {"mode": "on", "admitted": 3, "refused_by_code": {"x": 1}}
        assert "access" not in status["http"]

    def test_no_access_email_or_token_reaches_status_from_a_real_server(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.http import access

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        for name in access.ACCESS_ENV:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("EMBODIMENT_ACCESS_TEAM_DOMAIN", "synthetic-team.cloudflareaccess.com")
        monkeypatch.setenv("EMBODIMENT_ACCESS_AUD", "synthetic-aud")
        monkeypatch.setenv("EMBODIMENT_ACCESS_EMAILS", "operator@example.invalid")
        real = app_module.server_module.DashboardServer

        def on_a_free_port(*, config: Any, **kwargs: Any) -> Any:
            # The real server and guard, on an ephemeral loopback port: never the
            # live daemon's 8823.
            return real(config=dataclasses.replace(config, port=0), **kwargs)

        monkeypatch.setattr(app_module.server_module, "DashboardServer", on_a_free_port)
        application = app_module.main()
        assert application._server is not None, [
            r.to_dict() for r in application._state.ledger.read_all()
        ]
        try:
            status = application.status()
            assert status["access"]["mode"] == "on"
            assert status["access"]["admitted"] == 0
            assert status["access"]["refused_by_code"] == {}
            assert "access" not in status["http"]
            blob = json.dumps(status, ensure_ascii=False, default=str)
            for secretish in ("synthetic-team", "synthetic-aud", "operator@example.invalid"):
                assert secretish not in blob, secretish
        finally:
            application.close(deadline=2.0)


class TestDeviationD1:
    """Live 2026-10-24: typed turns never called search_library; d1 adds a prompt line
    (library turns only), a sharper description, and call counters."""

    def test_the_library_line_reaches_only_library_typed_turns(self):
        from embodiment.daemon import app as A

        assert "search_library" in A.LIBRARY_TOOL_PROMPT

    def test_the_search_description_tells_the_model_when_to_call_it(self):
        from embodiment.library import tools as T

        assert "BEFORE answering" in T._SEARCH_DESCRIPTION
        assert "newspapers" in T._SEARCH_DESCRIPTION

    def test_a_typed_library_turn_carries_the_line_and_a_voice_turn_does_not(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from embodiment.daemon import app as A

        script = ToolScript()
        h = _build(harness, tmp_path, complete=script)
        h.app.run_turn(SPEECH)
        voice_system = script.prompts[-1][0]["content"]
        h.app.controls().chat("golf?")
        typed_system = script.prompts[-1][0]["content"]
        assert A.LIBRARY_TOOL_PROMPT not in voice_system
        assert A.LIBRARY_TOOL_PROMPT in typed_system

    def test_library_tool_calls_are_counted_by_name(self, harness: Any, tmp_path: Path) -> None:
        script = ToolScript(_call("search_library", query="golf"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script)
        h.app.controls().chat("golf?")
        calls = h.app.status()["library"]["tool_calls"]
        assert calls["search_library"] == 1
        assert calls["read_passage"] == 0
