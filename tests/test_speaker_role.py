"""The configured speaker from the environment (``EMBODIMENT_SPEAKER_ROLE``, 0.28.1).

The owner's rig serves no ``senses``; the configured speaker (``AppConfig.role``) is the role a
built-in-persona conversation with no chosen role asks, typed and spoken, and the one role a
spoken turn asks without a measured voice latency. Unset or empty it is ``senses``, exactly as
before; a value that is not a role name falls back to ``senses`` and status says so.

Pinned on the shipped gateway seam over a fake ``urlopen`` (``tests/test_daemon_models.py``).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from embodiment import voice_latency as vl
from embodiment.daemon import app as app_module
from tests import test_daemon_app as base
from tests import test_daemon_models as models
from tests.test_daemon_app import REPLY, SPEECH, FakeEndpoint
from tests.test_daemon_models import TYPED, FakeCapabilities, Gateway, _wired

harness = base.harness
gateway = models.gateway

ENV = "EMBODIMENT_SPEAKER_ROLE"
WORKER = "worker"
SENSES = "senses"


def _from_env(monkeypatch: pytest.MonkeyPatch, value: Any) -> app_module.AppConfig:
    """The :class:`AppConfig` :func:`main` would build with *value* (``None``: unset)."""
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    realtime = SimpleNamespace(gateway_url="http://gateway.invalid", api_key="")
    config = app_module._config_from_env(realtime, app_module.RECALL_MODE_SEMANTIC, None)
    return dataclasses.replace(config, poll_interval_s=0.01)


def test_the_setting_is_named_once() -> None:
    assert app_module.ENV_SPEAKER_ROLE == ENV
    assert app_module.DEFAULT_SPEAKER_ROLE == SENSES


# ── 1. unset or empty: senses, as before ─────────────────────────────────────


@pytest.mark.parametrize("value", [None, "", "   "])
def test_unset_or_empty_is_senses_and_valid(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    config = _from_env(monkeypatch, value)
    assert config.role == SENSES
    assert config.role_valid is True
    assert config.role == app_module.AppConfig().role


def test_unset_status_names_the_setting_and_senses(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, None))
    assert h.app.status()["models"]["speaker"] == {
        "setting": ENV,
        "role": SENSES,
        "valid": True,
    }


# ── 2. worker: the configured speaker, typed and spoken, without a gate ──────


def test_worker_is_the_configured_role(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _from_env(monkeypatch, WORKER)
    assert config.role == WORKER
    assert config.role_valid is True


def test_a_typed_turn_asks_worker(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    assert h.app.conversation_role() == WORKER
    assert h.app.controls().chat(TYPED)["reply"] == REPLY
    (request,) = gateway.chat()
    assert request["body"]["model"] == WORKER
    assert request["timeout"] == 60.0


def test_a_spoken_turn_asks_worker_with_no_voice_gate(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    """worker's voice latency is unmeasured and no probe ever ran: as the configured
    speaker it is exempt, exactly as senses is when nothing is set."""
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    assert h.app.voice_latency.state(WORKER) == vl.UNMEASURED
    assert h.app.status()["models"]["voice_gate"] is None
    h.app.attach_ear("host", FakeEndpoint())
    assert h.app.run_turn(SPEECH).spoken == REPLY
    (request,) = gateway.chat()
    assert request["body"]["model"] == WORKER
    assert request["timeout"] == app_module.AppConfig().completion_deadline
    assert app_module.APP_VOICE_ROLE_GATED not in h.ledger_codes()
    assert h.spawned.jobs == [], "the configured speaker is never probed"


def test_status_names_worker(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    models = h.app.status()["models"]
    assert models["role"] == WORKER
    assert models["speaker"] == {"setting": ENV, "role": WORKER, "valid": True}


def test_the_session_summary_follows_the_configured_speaker(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    assert h.app.controls().chat(TYPED)["ok"]
    h.app.close(deadline=3.0)
    summaries = [
        r
        for r in gateway.requests
        if r["body"]["messages"][0].get("content") == app_module.SUMMARY_PROMPT
    ]
    assert summaries, "the summariser ran"
    assert {r["body"]["model"] for r in summaries} == {WORKER}


def test_going_back_to_the_configured_speaker_needs_no_listing(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    """A role the gateway does not list is still the configured speaker; choosing it is
    accepted without a poll (as senses is today), and an unserved one fails the turn with
    the existing record, never a fallback."""
    h = _wired(
        harness,
        tmp_path,
        config=_from_env(monkeypatch, "nobody"),
        capabilities=FakeCapabilities(roles=()),
    )
    assert h.app.set_conversation_role("nobody") == "nobody"
    assert h.app.conversation_role() == "nobody"
    h.app.controls().chat(TYPED)
    assert gateway.models() == ["nobody"]


# ── 3. not a role name: senses, start does not fail, status says invalid ────


@pytest.mark.parametrize("value", ["../x", "two words", "worker+senses", "x" * 65])
def test_an_invalid_value_falls_back_to_senses(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    config = _from_env(monkeypatch, value)
    assert config.role == SENSES
    assert config.role_valid is False


def test_an_invalid_value_starts_and_status_says_invalid(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, "../x"))
    h.app.start()
    try:
        assert h.app.status()["models"]["speaker"] == {
            "setting": ENV,
            "role": SENSES,
            "valid": False,
        }
        assert h.app.controls().chat(TYPED)["ok"]
        assert gateway.models() == [SENSES]
    finally:
        h.app.close(deadline=3.0)


# ── 4. a chosen role and a persona's own default still win ───────────────────


def test_a_chosen_role_wins_over_the_setting(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    assert h.app.set_conversation_role(SENSES) == SENSES
    assert h.app.conversation_role() == SENSES
    h.app.controls().chat(TYPED)
    assert gateway.models() == [SENSES]


def test_senses_chosen_beside_another_speaker_is_gated_like_any_other_role(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    """The exemption belongs to the configured speaker, not to the name senses."""
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    h.app.set_conversation_role(SENSES)
    assert len(h.spawned.jobs) == 1, "an unmeasured non-speaker role is probed"
    h.app.attach_ear("host", FakeEndpoint())
    result = h.app.run_turn(SPEECH)
    assert gateway.requests == []
    assert result.spoken == app_module.voice_gate_text(SENSES, vl.PROBING)


def test_a_persona_default_role_wins_over_the_setting(
    monkeypatch: pytest.MonkeyPatch, harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=_from_env(monkeypatch, WORKER))
    h.app.personas.create(persona_id="ada", name="Ada", language="en", default_role=SENSES)
    h.app.set_conversation_persona("ada")
    assert h.app.conversation_role() == SENSES
    h.app.controls().chat(TYPED)
    assert gateway.models() == [SENSES]


# ── the documents name it ────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parents[1]


def test_the_rollout_row_states_the_codes_default() -> None:
    text = (_ROOT / "docs" / "rollout-d5.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith(f"| `{ENV}` |")]
    assert len(rows) == 1
    default = rows[0].split(" | ")[1]
    assert default.startswith(f"`{app_module.AppConfig().role}`")
    assert 'status()["models"]["speaker"]["valid"]' in rows[0]


@pytest.mark.parametrize("doc", ["README.md", "CLAUDE.md", "explain"])
def test_each_document_names_the_setting_and_its_status(doc: str) -> None:
    from embodiment.explain.catalog import ENTRIES

    text = ENTRIES[()] if doc == "explain" else (_ROOT / doc).read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert f"`{ENV}`" in flat
    assert '`status()["models"]["speaker"]`' in flat
