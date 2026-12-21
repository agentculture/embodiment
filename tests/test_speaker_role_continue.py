"""The configured speaker on a continued conversation (``EMBODIMENT_SPEAKER_ROLE``, 0.28.3).

On continue, the role named in the conversation's log is kept as if it were chosen, so it
wins over the setting; a log that names no role, and a new conversation, ask the configured
speaker. Pinned on the shipped gateway seam over a fake ``urlopen``.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon import app as app_module
from embodiment.daemon.state import SESSIONS_DIRNAME
from tests import test_daemon_app as base
from tests import test_daemon_models as models
from tests.test_daemon_models import TYPED, FakeCapabilities, Gateway, _wired

harness = base.harness
gateway = models.gateway

WORKER = "worker"
SENSES = "senses"
WORKER_SPEAKER = app_module.AppConfig(
    poll_interval_s=0.01, gateway_url="http://gateway.invalid", role=WORKER
)


def _old_conversation(h: Any, name: str, role: Optional[str]) -> str:
    """A conversation log with one reply; its assistant record names *role* (``None``: none)."""
    reply: dict[str, Any] = {"ts": 2.0, "role": "assistant", "text": "שלום"}
    if role is not None:
        reply[app_module.CHAT_ROLE_FIELD] = role
    log = Path(h.state.dir) / SESSIONS_DIRNAME / f"{name}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"ts": 1.0, "role": "user", "text": "היי"}, reply]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return name


def test_the_role_in_the_log_wins_over_the_setting(
    harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=WORKER_SPEAKER)
    old = _old_conversation(h, "on-senses", SENSES)
    assert h.app.conversation_role(old) == SENSES
    assert h.app.controls().chat(TYPED, conversation=old)["ok"]
    assert gateway.chat()[-1]["body"]["model"] == SENSES


def test_a_log_that_names_no_role_asks_the_setting(
    harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=WORKER_SPEAKER)
    old = _old_conversation(h, "no-role", None)
    assert h.app.conversation_role(old) == WORKER
    assert h.app.controls().chat(TYPED, conversation=old)["ok"]
    assert gateway.chat()[-1]["body"]["model"] == WORKER


def test_a_new_conversation_asks_the_setting(
    harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    h = _wired(harness, tmp_path, config=WORKER_SPEAKER)
    _old_conversation(h, "on-senses", SENSES)
    h.app.controls().new_conversation()
    assert h.app.conversation_role() == WORKER
    assert h.app.controls().chat(TYPED)["ok"]
    assert gateway.chat()[-1]["body"]["model"] == WORKER


def test_an_unserved_name_is_valid_with_no_model_or_host(
    harness: Any, tmp_path: Path, gateway: Gateway
) -> None:
    """What ``docs/rollout-d5.md`` tells the operator: ``valid`` cannot tell an unserved
    name from a served one; ``model`` and ``host`` read null."""
    config = dataclasses.replace(WORKER_SPEAKER, role="nobody")
    h = _wired(harness, tmp_path, config=config, capabilities=FakeCapabilities(roles=()))
    status = h.app.status()["models"]
    assert status["speaker"]["valid"] is True
    assert (status["role"], status["model"], status["host"]) == ("nobody", None, None)
