"""The D5 release (plan task t25): what ``status`` counts, the declared codes, the realtime
path left alone, the state files' format versions and the written rollout.

Each section is one acceptance criterion of the task. Fakes only; nothing here touches a
running service.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from embodiment.arrivals import store as arrivals_store
from embodiment.daemon import context_strip as cs
from embodiment.explain.catalog import ENTRIES
from embodiment.push import keys as push_keys
from embodiment.push import subscriptions as push_subscriptions
from embodiment.runs import book as run_book
from tests import test_daemon_arrival_turns as base
from tests.test_context_strip import GOLF, FakeEmbedder, _strip
from tests.test_daemon_app import harness as _harness

harness = _harness

_ROOT = Path(__file__).resolve().parent.parent
_ROLLOUT = _ROOT / "docs" / "rollout-d5.md"

# ── criterion 1: status counts what D5 adds ──────────────────────────────────────────


class TestStatusCounts:
    def test_arrivals_block_counts_the_store(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        event = {"id": "wf-1", "source": "relay", "type": "t", "text": "x", "level": "normal"}
        w.app.controls().event_inlet(event)
        w.app.controls().event_inlet(event)
        block = w.app.status()["arrivals"]
        assert block["enabled"] is True
        assert block["kept"] == 1
        assert block["unseen"] == 1
        assert block["duplicates"] == 1

    def test_arrivals_block_says_off_without_a_store(self, harness: Any) -> None:
        h = harness()
        h.app._arrivals = None
        h.app._runs = None
        assert h.app.status()["arrivals"] == {"enabled": False}

    def test_the_strip_block_is_present_and_carries_no_context(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        block = w.app.status()["context_strip"]
        assert block["reads"] == 0
        assert block["enabled"] in (True, False)
        assert "points" not in block

    def test_every_d5_block_is_in_status(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        status = w.app.status()
        for key in (
            "runs",
            "inlet",
            "arrivals",
            "proactive",
            "arrival_audio",
            "push",
            "context_strip",
        ):
            assert key in status, key

    def test_strip_counts_reads_and_each_failure_code(self) -> None:
        records: list[tuple[str, str]] = []
        strip = _strip([GOLF], FakeEmbedder(fail=True), records=records)
        strip.read()
        strip.read()
        block = strip.status()
        assert block["reads"] == 2
        assert block["refreshes"] == 2  # an unavailable answer is tried again at the next read
        assert block["state"] == cs.STATE_UNAVAILABLE
        assert block["embed_failures"] >= 1
        assert block["failures"] == {cs.STRIP_EMBED_FAILED: 2}

    def test_strip_counts_a_missing_embedder(self) -> None:
        strip = cs.ContextStrip(source=lambda: [GOLF], embed=None, record=lambda c, r: None)
        strip.read()
        block = strip.status()
        assert block["enabled"] is False
        assert block["failures"] == {cs.STRIP_NO_EMBEDDER: 1}

    def test_strip_counts_a_source_that_raises(self) -> None:
        def broken() -> list[str]:
            raise OSError("down")

        strip = cs.ContextStrip(source=broken, embed=None, record=lambda c, r: None)
        strip.read()
        assert strip.status()["failures"][cs.STRIP_REFRESH_FAILED] == 1


# ── criterion 1: every code D5 adds is declared ───────────────────────────────────────

#: The modules D5 added, whose module-level code constants are all D5's.
_D5_MODULES = (
    "embodiment/runs/book.py",
    "embodiment/runs/config.py",
    "embodiment/runs/control.py",
    "embodiment/runs/follow.py",
    "embodiment/runs/gate.py",
    "embodiment/runs/lane.py",
    "embodiment/runs/tool.py",
    "embodiment/push/service.py",
    "embodiment/push/subscriptions.py",
    "embodiment/arrivals/inlet.py",
    "embodiment/daemon/arrival_turns.py",
    "embodiment/daemon/arrival_voice.py",
    "embodiment/daemon/context_strip.py",
    "embodiment/daemon/push_relay.py",
    "embodiment/decider.py",
    "embodiment/http/run_routes.py",
    "embodiment/http/push_routes.py",
)
_CODE = re.compile(r"^[a-z]+(-[a-z0-9]+)+$")
#: Names the modules share with older code: not D5's to declare.
_NOT_D5_CODES = {"http-bad-request", "http-unknown-route", "http-method-not-allowed"}


def _constants(path: str) -> Iterator[tuple[str, str]]:
    tree = ast.parse((_ROOT / path).read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and _CODE.match(node.value.value)
            and isinstance(node.targets[0], ast.Name)
        ):
            yield node.targets[0].id, node.value.value


def _d5_codes() -> set[str]:
    return {v for path in _D5_MODULES for _, v in _constants(path)} - _NOT_D5_CODES


#: Codes the task reports named, each of which must be a constant in its module.
_NAMED = {
    "app-arrival-tone-failed": "embodiment/daemon/arrival_voice.py",
    "app-arrival-audio-fault": "embodiment/daemon/arrival_voice.py",
    "context-strip-embed-failed": "embodiment/daemon/context_strip.py",
    "context-strip-no-embedder": "embodiment/daemon/context_strip.py",
    "context-strip-refresh-failed": "embodiment/daemon/context_strip.py",
    "push-send-failed": "embodiment/daemon/push_relay.py",
    "push-queue-full": "embodiment/daemon/push_relay.py",
    "push-worker-failed": "embodiment/daemon/push_relay.py",
    "push-not-configured": "embodiment/http/push_routes.py",
    "push-no-key": "embodiment/daemon/push_relay.py",
    "push-refused-bad-endpoint": "embodiment/push/subscriptions.py",
    "push-refused-bad-keys": "embodiment/push/subscriptions.py",
    "push-refused-too-many": "embodiment/push/subscriptions.py",
    "push-refused-save-failed": "embodiment/push/subscriptions.py",
    "inlet-reserved-source": "embodiment/arrivals/inlet.py",
    "run-refused-read-timeout": "embodiment/runs/control.py",
}


class TestCodesAreDeclared:
    @pytest.mark.parametrize("code", sorted(_NAMED))
    def test_a_reported_code_is_a_named_constant_of_its_module(self, code: str) -> None:
        assert code in {v for _, v in _constants(_NAMED[code])}

    def test_the_explain_root_names_every_code_d5_adds(self) -> None:
        root = ENTRIES[()]
        missing = sorted(code for code in _d5_codes() if f"`{code}`" not in root)
        assert missing == []

    def test_the_record_calls_of_d5_modules_never_pass_a_literal_code(self) -> None:
        """A failure path records a declared constant, never a string typed at the call."""
        literal: list[str] = []
        for path in _D5_MODULES + ("embodiment/daemon/inlet_host.py", "embodiment/silence.py"):
            tree = ast.parse((_ROOT / path).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and node.args and _records(node.func):
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        literal.append(f"{path}:{node.lineno}")
        assert literal == []


def _records(func: ast.expr) -> bool:
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return bool(re.search(r"record|degrad", name))


# ── criterion 2: the realtime path is not changed by D5 ───────────────────────────────

#: Hashes of the source as it was at 0.26.0 (the commit D5 started from).
_EARS_THREAD = "46124a509a12c06a9d3cde5d3633f7a21b1ac45715849d3aabe7e1607b9979d2"
_ON_EVENT = "8b3ba26a1b2fa678f455aabe4efbd98f9e079401ba76dd67666f5143242ccb29"
_BARGE_IN = "5ec66312f04629ef8eec906c6d43505514d9137dc8a53c523ca1be414e58cda6"
_LOOP_CALL = "bb20fb4d8837f981046ef105d1c2d172003ec7cdf3e130ede1e947e8fae62a6f"
_MESH_CLIENT = "f5c15bf1a8bfe45c085e11f82d474a738b5100f165a73dfdf4005fd2a635d777"
_PIN_HELP = (
    "D5 must not change this (claims c21 and c25). If a later change must, change the pin "
    "in the same commit and say why."
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _function_source(path: str, name: str) -> str:
    code = (_ROOT / path).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(code, node) or ""
    raise AssertionError(f"{path} has no function {name}")


class TestTheRealtimePathIsLeftAlone:
    @pytest.mark.parametrize(
        ("name", "digest"),
        [("_ears_main", _EARS_THREAD), ("_on_event", _ON_EVENT), ("_barge_in", _BARGE_IN)],
    )
    def test_the_ears_thread_and_barge_in_source(self, name: str, digest: str) -> None:
        source = _function_source("embodiment/daemon/app.py", name)
        assert _digest(source) == digest, _PIN_HELP

    def test_the_loop_call_in_turn_py(self) -> None:
        code = (_ROOT / "embodiment/turn.py").read_text(encoding="utf-8")
        calls = [
            ast.get_source_segment(code, n)
            for n in ast.walk(ast.parse(code))
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "loop_run"
        ]
        assert len(calls) == 1
        assert _digest(calls[0] or "") == _LOOP_CALL, _PIN_HELP

    def test_the_mesh_client_file(self) -> None:
        raw = (_ROOT / "embodiment/mesh_client.py").read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(raw).hexdigest() == _MESH_CLIENT, _PIN_HELP

    def test_the_barge_in_bound(self) -> None:
        from embodiment.voice import BARGE_IN_BOUND_S

        assert BARGE_IN_BOUND_S == 0.2


# ── criterion 3: the state files carry format versions ────────────────────────────────


class TestStateFilesAreVersioned:
    def test_the_run_book_writes_its_version(self, tmp_path: Path) -> None:
        path = tmp_path / run_book.RUNS_NAME
        book = run_book.RunBook(path)
        assert book.plan("c1", key="k1", request={"task": "t"}).ok
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == run_book.FORMAT_VERSION == 1

    def test_the_arrivals_store_writes_format_2(self, tmp_path: Path) -> None:
        path = tmp_path / arrivals_store.ARRIVALS_NAME
        store = arrivals_store.ArrivalStore(path)
        assert store.add("e1", arrivals_store.NORMAL, "relay", "text", 1_800_000_000.0).ok
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == arrivals_store.FORMAT_VERSION == 2

    def test_a_file_of_another_version_is_set_aside_not_read(self, tmp_path: Path) -> None:
        path = tmp_path / arrivals_store.ARRIVALS_NAME
        path.write_text(json.dumps({"version": 99, "arrivals": {}}), encoding="utf-8")
        store = arrivals_store.ArrivalStore(path)
        assert store.list() == []
        assert (tmp_path / f"{arrivals_store.ARRIVALS_NAME}.unreadable").exists()

    def test_the_push_files_write_theirs(self, tmp_path: Path) -> None:
        keys = push_keys.VapidKeys(tmp_path / push_keys.VAPID_NAME)
        assert keys.ok
        subs = push_subscriptions.SubscriptionStore(
            tmp_path / push_subscriptions.SUBSCRIPTIONS_NAME
        )
        assert subs.add(_subscription()).ok
        vapid = json.loads((tmp_path / push_keys.VAPID_NAME).read_text(encoding="utf-8"))
        saved = json.loads(
            (tmp_path / push_subscriptions.SUBSCRIPTIONS_NAME).read_text(encoding="utf-8")
        )
        assert vapid["version"] == push_keys.FORMAT_VERSION
        assert saved["version"] == push_subscriptions.FORMAT_VERSION

    def test_the_rollout_names_each_version(self) -> None:
        text = _ROLLOUT.read_text(encoding="utf-8")
        for name, version in (
            (run_book.RUNS_NAME, run_book.FORMAT_VERSION),
            (arrivals_store.ARRIVALS_NAME, arrivals_store.FORMAT_VERSION),
            (push_keys.VAPID_NAME, push_keys.FORMAT_VERSION),
            (push_subscriptions.SUBSCRIPTIONS_NAME, push_subscriptions.FORMAT_VERSION),
        ):
            row = next(line for line in text.splitlines() if f"`{name}`" in line)
            assert f"| {version} |" in row, name


def _subscription() -> dict[str, Any]:
    from tests.test_push import subscription

    return subscription("one")


# ── criterion 3: the written rollout and roll back ────────────────────────────────────


class TestTheRolloutDocument:
    @pytest.fixture(scope="class")
    def text(self) -> str:
        return _ROLLOUT.read_text(encoding="utf-8")

    def test_it_names_every_setting_d5_reads(self, text: str) -> None:
        from embodiment.daemon import arrival_turns, arrival_voice
        from embodiment.runs import config

        for name in (
            config.ENV_AGENT,
            config.ENV_HARNESS,
            config.ENV_REPOS,
            config.ENV_SOCKET,
            config.ENV_DECIDER_DOMAIN,
            arrival_turns.ENV_PROACTIVE_TURNS,
            arrival_voice.ENV_SPEECH_LEVEL,
            "EMBODIMENT_PUBLIC_HOSTNAME",
        ):
            assert f"`{name}`" in text, name

    def test_it_states_the_defaults_the_code_has(self, text: str) -> None:
        from embodiment.daemon import arrival_voice
        from embodiment.daemon.app import AppConfig
        from embodiment.runs import config

        flat = " ".join(text.split())
        assert AppConfig().proactive_turns is False
        assert AppConfig().speech_level == arrival_voice.DEFAULT_SPEECH_LEVEL == "off"
        assert "| `EMBODIMENT_PROACTIVE_TURNS` | **off** (unset)" in flat
        assert "| `EMBODIMENT_SPEECH_LEVEL` | **off** (unset" in flat
        assert "Every lane is off by default" in flat
        assert f"| `{config.DEFAULT_DECIDER_DOMAIN}` |" in text.replace("**", "") or (
            f"`{config.DEFAULT_DECIDER_DOMAIN}`" in text
        )

    def test_it_covers_rollout_rollback_and_never(self, text: str) -> None:
        for heading in (
            "## The settings, and what each one does by default",
            "## The state files",
            "## The order to turn things on",
            "## Rolling back",
            "## What an operator must never do",
        ):
            assert heading in text

    def test_it_says_the_strip_is_not_built_and_the_run_is_not_verified(self, text: str) -> None:
        flat = " ".join(text.split())
        assert "is not built yet" in flat
        assert "NOT VERIFIED" in flat

    def test_it_names_no_machine_no_dot_path_and_no_token(self, text: str) -> None:
        assert not re.search(r"(?:~|/home/[a-z]+)/\.[a-z]", text)
        assert not re.search(r"\b[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\b", text)
        assert not re.search(r"[A-Za-z0-9_-]{32,}", text)
        assert "thor" in text

    def test_every_status_key_it_tells_the_operator_to_read_exists(
        self, harness: Any, tmp_path: Path, text: str
    ) -> None:
        status = base._world(harness, tmp_path).app.status()
        keys = set(re.findall(r'status\["([a-z_]+)"\]', text))
        assert keys
        assert sorted(keys - set(status)) == []
