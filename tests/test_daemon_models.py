"""Daemon wiring B (t12): the conversation's model, its distinct failure, its trace, the gate.

Pinned on the REAL gateway seam (:func:`app_module.gateway_seam` over
:func:`app_module.http_complete`) with ``urllib.request.urlopen`` replaced, so a test
reads the request the gateway would have received (its ``model`` and its timeout)
and nothing reaches a real gateway:

* the seam and the voice path read the turn's role from ONE holder; the session
  summary stays on senses whatever the conversation chose;
* a 404 ``role_infeasible``, 503 ``role_unverified`` or 429 from the chosen role is
  ``app-text-model-unavailable`` (never the gateway-down ``turn-seam-aborted``), and
  the gateway sees exactly one request;
* every assistant record names the role, model and host the capabilities snapshot
  reported; stt, tts, realtime and recall see the same calls whatever role is chosen;
* a spoken turn on an unmeasured role asks it nothing and says so; once a probe is
  recorded it uses the role under the derived deadline (plan risk r2: h45 in the
  measured state, beside h49).
"""

from __future__ import annotations

import urllib.error
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.state import DaemonState
from embodiment.turn import DEGRADED_SEAM_ABORTED
from tests import _daemon_models_support as support
from tests._daemon_models_support import (
    SENSES,
    TYPED,
    UNAVAILABLE,
    WORKER,
    FakeCapabilities,
    Gateway,
    _assistant_records,
    _http_error,
    _measure,
    _wav,
    _wired,
)
from tests.test_daemon_app import SPEECH, FakeEndpoint

gateway = support.gateway
harness = support.harness


# ── one holder: the seam and the voice path; summary stays on senses ─────────


class TestOneHolder:
    def test_the_default_is_senses_and_its_spoken_bound_is_unchanged(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        assert h.app.conversation_role() == "senses"
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        (request,) = gateway.chat()
        assert request["body"]["model"] == "senses"
        assert request["timeout"] == app_module.AppConfig().completion_deadline == 60.0

    def test_a_typed_turn_asks_the_chosen_role(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        assert h.app.set_conversation_role("worker") == "worker"
        assert h.app.conversation_role() == "worker"
        assert h.app.controls().chat(TYPED)["ok"]
        assert gateway.models() == ["worker"]

    def test_the_session_summary_names_senses_with_worker_chosen(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        assert h.app.controls().chat(TYPED)["ok"]
        h.app.close(deadline=3.0)
        summaries = [
            r
            for r in gateway.requests
            if r["body"]["messages"][0].get("content") == app_module.SUMMARY_PROMPT
        ]
        assert summaries, "the summariser ran"
        assert {r["body"]["model"] for r in summaries} == {"senses"}
        assert [r["body"]["model"] for r in gateway.chat()] == ["worker"]

    def test_a_persona_default_role_is_the_conversation_default(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.personas.create(persona_id="ada", name="Ada", language="en", default_role="worker")
        h.app.set_conversation_persona("ada")
        assert h.app.conversation_role() == "worker"
        h.app.controls().chat(TYPED)
        assert gateway.models() == ["worker"]

    def test_an_unknown_role_is_refused_and_changes_nothing(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        assert h.app.set_conversation_role("cortex") is None
        assert h.app.set_conversation_role("../x") is None
        assert h.app.conversation_role() == "senses"
        assert h.spawned.jobs == []

    def test_continuing_restores_the_role(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        assert h.app.controls().chat(TYPED)["ok"]
        old = _assistant_records(h.state)[-1]["_log"]
        h.app.controls().new_conversation()
        h.app.controls().chat(TYPED)
        assert gateway.chat()[-1]["body"]["model"] == "senses"
        assert h.app.conversation_role(old) == "worker"
        assert h.app.controls().chat(TYPED, conversation=old)["ok"]
        assert gateway.chat()[-1]["body"]["model"] == "worker"

    def test_continuing_restores_the_role_after_a_restart(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        state_dir = tmp_path / "shared"
        first = _wired(harness, tmp_path, state=DaemonState(state_dir))
        first.app.set_conversation_role("worker")
        first.app.controls().chat(TYPED)
        old = _assistant_records(first.state)[-1]["_log"]
        second = _wired(harness, tmp_path, state=DaemonState(state_dir))
        assert second.app.conversation_role(old) == "worker"
        second.app.controls().chat(TYPED, conversation=old)
        assert gateway.chat()[-1]["body"]["model"] == "worker"

    def test_the_capabilities_poller_starts_and_stops_with_the_daemon(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.start()
        assert h.capabilities.started == 1
        h.app.close(deadline=3.0)
        assert h.capabilities.stopped == 1


class TestTextModelUnavailable:
    @pytest.mark.parametrize("status,body", UNAVAILABLE)
    def test_http_complete_names_the_role_and_the_status(
        self, gateway: Gateway, status: int, body: dict[str, Any]
    ) -> None:
        gateway.fail = _http_error(status, body)
        with pytest.raises(app_module.TextModelUnavailable) as raised:
            app_module.http_complete([], gateway_url="http://gateway.invalid", role="worker")
        assert (raised.value.role, raised.value.status) == ("worker", status)
        assert len(gateway.requests) == 1

    def test_another_404_is_not_classified(self, gateway: Gateway) -> None:
        gateway.fail = _http_error(404, {"error": "not_found"})
        with pytest.raises(urllib.error.HTTPError) as raised:
            app_module.http_complete([], gateway_url="http://gateway.invalid", role="worker")
        assert not isinstance(raised.value, app_module.TextModelUnavailable)

    @pytest.mark.parametrize("status,body", UNAVAILABLE)
    def test_a_typed_turn_answers_the_distinct_code_after_one_request(
        self,
        harness: Any,
        tmp_path: Path,
        gateway: Gateway,
        status: int,
        body: dict[str, Any],
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        gateway.fail = _http_error(status, body)
        answer = h.app.controls().chat(TYPED)
        assert answer["code"] == app_module.APP_TEXT_MODEL_UNAVAILABLE
        assert answer["ok"] is False
        assert "worker" in answer["reply"]
        assert answer["reply"] != app_module.FALLBACK_TEXT
        assert len(gateway.chat()) == 1, "never retried, never sent to another role"
        assert gateway.models() == ["worker"]
        codes = h.ledger_codes()
        assert app_module.APP_TEXT_MODEL_UNAVAILABLE in codes
        assert DEGRADED_SEAM_ABORTED not in codes

    @pytest.mark.parametrize("status,body", UNAVAILABLE)
    def test_a_spoken_turn_says_so_after_one_request(
        self,
        harness: Any,
        tmp_path: Path,
        gateway: Gateway,
        status: int,
        body: dict[str, Any],
    ) -> None:
        h = _wired(harness, tmp_path)
        _measure(h)
        h.app.set_conversation_role("worker")
        gateway.fail = _http_error(status, body)
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert "worker" in result.spoken
        assert len(gateway.chat()) == 1
        assert app_module.APP_TEXT_MODEL_UNAVAILABLE in h.ledger_codes()

    def test_the_gateway_down_path_keeps_its_own_code(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        gateway.fail = urllib.error.URLError("refused")
        answer = h.app.controls().chat(TYPED)
        assert answer["code"] != app_module.APP_TEXT_MODEL_UNAVAILABLE
        assert answer["reply"] == app_module.FALLBACK_TEXT
        codes = h.ledger_codes()
        assert DEGRADED_SEAM_ABORTED in codes
        assert app_module.APP_TEXT_MODEL_UNAVAILABLE not in codes


__all__ = [
    "FakeCapabilities",
    "Gateway",
    "SENSES",
    "TYPED",
    "WORKER",
    "_assistant_records",
    "_wav",
    "_wired",
    "gateway",
]
