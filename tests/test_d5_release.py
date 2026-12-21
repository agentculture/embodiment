"""The D5 release (plan task t25): what ``status`` counts, the declared codes, the realtime
path left alone, the state files' format versions and the written rollout.

Each section is one acceptance criterion of the task. Fakes only; nothing here touches a
running service.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import default as arrivals_default
from embodiment.arrivals import store as arrivals_store
from embodiment.daemon import context_strip as cs
from embodiment.explain.catalog import ENTRIES
from embodiment.push import keys as push_keys
from embodiment.push import subscriptions as push_subscriptions
from embodiment.runs import book as run_book
from tests import _d5_release_support as support
from tests import test_daemon_arrival_turns as base
from tests._d5_release_support import (
    _D5_MODULES,
    _NAMED,
    _ROLLOUT,
    _ROOT,
    _constants,
    _d5_codes,
    _files,
    _records,
    _subscription,
)
from tests.test_context_strip import GOLF, FakeEmbedder, _strip

harness = support.harness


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
        strip = cs.ContextStrip(
            source=lambda: [GOLF], embed=None, record=lambda c, r: None, enabled=True
        )
        strip.read()
        block = strip.status()
        assert block["enabled"] is True
        assert block["embedder"] is False
        assert block["failures"] == {cs.STRIP_NO_EMBEDDER: 1}

    def test_strip_counts_a_source_that_raises(self) -> None:
        def broken() -> list[str]:
            raise OSError("down")

        strip = cs.ContextStrip(source=broken, embed=None, record=lambda c, r: None, enabled=True)
        strip.read()
        assert strip.status()["failures"][cs.STRIP_REFRESH_FAILED] == 1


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
            for file in _files(path):
                tree = ast.parse(file.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and node.args and _records(node.func):
                        first = node.args[0]
                        if isinstance(first, ast.Constant) and isinstance(first.value, str):
                            literal.append(f"{file.relative_to(_ROOT)}:{node.lineno}")
        assert literal == []


class TestTheRunClaimCheckDocuments:
    @pytest.mark.parametrize("doc", ["CLAUDE.md", "README.md", "docs/rollout-d5.md", "explain"])
    def test_the_run_claim_check_is_described_as_built_and_measured(self, doc: str) -> None:
        """Review finding 6: the measurement was run (2026-12-15), and a correction is attached
        to the reply it names by reference, not to whatever reply it follows."""
        text = ENTRIES[()] if doc == "explain" else (_ROOT / doc).read_text(encoding="utf-8")
        flat = " ".join(text.split())
        assert "2026-12-15-reply-claims.md" in flat
        assert "not yet run" not in flat
        assert "follows the reply" not in flat
        assert "the reply it corrects" in flat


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

    def test_the_default_conversation_writes_format_1(self, tmp_path: Path) -> None:
        path = tmp_path / arrivals_default.DEFAULT_NAME
        assert arrivals_default.DefaultConversation(path).set("c1", arrivals_default.SET_BY_MOVE)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == arrivals_default.FORMAT_VERSION == 1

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
            (arrivals_default.DEFAULT_NAME, arrivals_default.FORMAT_VERSION),
        ):
            row = next(line for line in text.splitlines() if f"`{name}`" in line)
            assert f"| {version} |" in row, name
