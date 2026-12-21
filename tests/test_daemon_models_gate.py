"""The trace of the model a turn used, and the voice gate on a role not yet measured."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from embodiment import voice_latency as vl
from embodiment.daemon import app as app_module
from embodiment.memory import MemorySeams, RoomMemory, SemanticRecall
from tests import _daemon_models_support as support
from tests._daemon_models_support import (
    SENSES,
    TYPED,
    WORKER,
    FakeCapabilities,
    Gateway,
    _assistant_records,
    _measure,
    _wav,
    _wired,
)
from tests.test_daemon_app import REPLY, SPEECH, FakeEndpoint

gateway = support.gateway
harness = support.harness


# ── the trace, and the lanes the role must not touch ─────────────────────────


class TestTrace:
    def test_every_assistant_record_names_role_model_and_host(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        h.app.controls().chat(TYPED)
        _measure(h)
        h.app.set_conversation_role("worker")
        h.app.run_turn(SPEECH)
        h.app.controls().chat(TYPED)
        traces = [
            (
                r[app_module.CHAT_ROLE_FIELD],
                r[app_module.CHAT_MODEL_FIELD],
                r[app_module.CHAT_HOST_FIELD],
            )
            for r in _assistant_records(h.state)
        ]
        senses = (SENSES.role, SENSES.model, SENSES.host)
        worker = (WORKER.role, WORKER.model, WORKER.host)
        assert traces == [senses, senses, worker, worker]

    def test_a_role_the_snapshot_does_not_list_records_no_invented_model(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path, capabilities=FakeCapabilities(roles=()))
        h.app.controls().chat(TYPED)
        (record,) = _assistant_records(h.state)
        assert record[app_module.CHAT_ROLE_FIELD] == "senses"
        assert record[app_module.CHAT_MODEL_FIELD] is None
        assert record[app_module.CHAT_HOST_FIELD] is None

    def test_stt_tts_realtime_and_recall_are_unchanged_by_the_role(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        seen: dict[str, list[Any]] = {"tts": [], "stt": [], "recall": []}

        def run(role: Optional[str]) -> dict[str, list[Any]]:
            for key in seen:
                seen[key] = []
            memory = RoomMemory(
                tmp_path / f"memory-{role}",
                scope="gwen",
                seams=MemorySeams(
                    recall_fn=lambda query, **kw: (
                        seen["recall"].append((query, sorted(kw)))
                        or SimpleNamespace(ok=True, records=[], degradation=None)
                    ),
                    remember_fn=lambda text, **kw: SimpleNamespace(
                        ok=True, record_id="r1", degradation=None
                    ),
                ),
                semantic=SemanticRecall(embed_probe=lambda: False),
            )
            h = _wired(
                harness,
                tmp_path,
                memory=memory,
                synthesize=lambda sentence, config: (
                    seen["tts"].append((sentence, config)) or b"\x00\x00"
                ),
                lanes_extra={
                    "stt": lambda audio, filename, content_type: (
                        seen["stt"].append((audio, filename, content_type)) or TYPED
                    )
                },
            )
            if role is not None:
                _measure(h, role)
                h.app.set_conversation_role(role)
            h.app.attach_ear("host", FakeEndpoint())
            h.app.run_turn(SPEECH)
            assert h.app.controls().clip(_wav(), None)["ok"]
            return {k: list(v) for k, v in seen.items()} | {"rates": list(h.declared_rates)}

        before = run(None)
        after = run("worker")
        assert before["tts"]
        assert before["stt"]
        assert before["recall"]
        assert after == before


# ── the voice gate ───────────────────────────────────────────────────────────


class TestVoiceGate:
    def test_choosing_an_unmeasured_role_probes_once_in_the_background(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        h.app.set_conversation_role("worker")
        assert len(h.spawned.jobs) == 1, "concurrent picks do not double-probe"
        assert gateway.requests == [], "the probe is in the background"
        h.spawned.run_all()
        assert gateway.models() == ["worker"] * vl.MEASURED_MIN_SAMPLES
        assert h.app.voice_latency.state("worker") == vl.MEASURED

    def test_senses_is_exempt_and_never_probed(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("senses")
        assert h.spawned.jobs == []
        h.app.attach_ear("host", FakeEndpoint())
        assert h.app.run_turn(SPEECH).spoken == REPLY

    def test_a_spoken_turn_while_probing_asks_nothing_and_says_probing(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")  # the probe is held, not run
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert gateway.requests == []
        assert result.spoken == app_module.voice_gate_text("worker", vl.PROBING)
        assert app_module.APP_VOICE_ROLE_GATED in h.ledger_codes()
        record = _assistant_records(h.state)[-1]
        assert record[app_module.VOICE_GATE_FIELD] == vl.PROBING
        assert h.app.status()["models"]["voice_gate"] == vl.PROBING

    def test_a_spoken_turn_after_a_failed_probe_says_unavailable(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        gateway.fail = urllib.error.URLError("down")
        h.spawned.run_all()
        gateway.fail = None
        gateway.requests.clear()
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert gateway.requests == []
        assert result.spoken == app_module.voice_gate_text("worker", vl.UNMEASURED)
        assert result.spoken != app_module.voice_gate_text("worker", vl.PROBING)

    def test_a_typed_turn_is_not_gated(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        assert h.app.controls().chat(TYPED)["reply"] == REPLY
        assert gateway.models() == ["worker"]
        assert gateway.requests[0]["timeout"] == 60.0

    def test_after_a_recorded_probe_a_spoken_turn_names_worker_under_the_derived_deadline(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        h.spawned.run_all()
        deadline = h.app.voice_latency.spoken_deadline("worker")
        assert deadline is not None
        assert deadline != 60.0
        gateway.requests.clear()
        h.app.attach_ear("host", FakeEndpoint())
        assert h.app.run_turn(SPEECH).spoken == REPLY
        (request,) = gateway.chat()
        assert request["body"]["model"] == "worker"
        assert request["timeout"] == deadline

    def test_a_live_spoken_turn_adds_a_sample_so_the_p90_follows_the_rig(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        """Review of #117, finding 9: only the probe ever recorded, so the p90 froze at
        probe time while the docstring said live turns keep adding samples."""
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        h.spawned.run_all()
        before = h.app.voice_latency.snapshot()["worker"]["n"]
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        assert h.app.voice_latency.snapshot()["worker"]["n"] == before + 1

    def test_a_spoken_completion_cut_off_by_its_deadline_is_a_censored_sample(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        """Lesson 1: a call cut at the deadline took AT LEAST that long; dropping it
        would bias the p90 low exactly when the rig is slow."""
        h = _wired(harness, tmp_path)
        h.app.set_conversation_role("worker")
        h.spawned.run_all()
        deadline = h.app.voice_latency.spoken_deadline("worker")
        gateway.fail = TimeoutError("timed out")
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        store = h.app.voice_latency
        samples = json.loads(store._path.read_text(encoding="utf-8"))["worker"]["samples"]
        assert samples[-1]["censored"] is True
        assert samples[-1]["completion_s"] == deadline

    def test_status_reports_the_role_the_snapshot_and_latency(
        self, harness: Any, tmp_path: Path, gateway: Gateway
    ) -> None:
        h = _wired(harness, tmp_path)
        _measure(h)
        h.app.set_conversation_role("worker")
        models = h.app.status()["models"]
        assert models["role"] == "worker"
        assert models["voice_gate"] is None
        assert [r["role"] for r in models["roles"]] == ["senses", "worker"]
        assert models["voice_latency"]["worker"]["state"] == vl.MEASURED
        assert models["stale"] is False
