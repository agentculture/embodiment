"""The run-claim check in the daemon (D5, owner decision): an operator's reply that claims a
run action no run tool performed is followed by one correction, in the transcript and on the
bus, decided by the gateway's decision model and off unless the operator turns it on.

The worker is driven by hand here (``pump``) unless a test is about the worker itself.
Fakes only; nothing here touches a running service.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import silence
from embodiment.daemon import app as app_module
from embodiment.daemon import history as history_module
from embodiment.daemon.app import AppConfig
from embodiment.decider import DECIDER_TIMEOUT
from embodiment.runs import gate as gate_module
from embodiment.runs import tool as tool_module
from tests import _daemon_run_claims_support as support
from tests import test_daemon_arrival_turns as arrival_base
from tests import test_daemon_mesh as mesh_base
from tests import test_daemon_runs as runs_base
from tests._daemon_run_claims_support import (
    CLAIM,
    HEBREW,
    REPLY,
    TYPED,
    C,
    Decider,
    _built,
    _call,
    _correction,
    _corrections,
    _drain,
    _says,
    _status,
    _turns,
)
from tests.runs_fakes import FakeCore
from tests.test_mesh_client import FakeIrcd, make_config

harness = support.harness
ircd = support.ircd


# ── when there is no check ─────────────────────────────────────────────────────────


class TestNoCheck:
    def test_the_switch_is_off_by_default(self, harness: Any, tmp_path: Path) -> None:
        assert AppConfig().run_claim_check is False
        h = _built(harness, tmp_path, _says(CLAIM), on=False)
        h.app.controls().chat(TYPED)
        _drain(h)
        assert h.decider.claim_requests() == []
        assert _corrections(h) == []
        status = _status(h)
        assert status["enabled"] is False
        assert status["turn_on_with"] == "EMBODIMENT_RUN_CLAIM_CHECK=on"

    def test_the_lane_is_off(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), lane=False)
        h.app.controls().chat(TYPED)
        _drain(h)
        assert _status(h)["asked"] == 0
        assert _corrections(h) == []
        assert "runs lane" in _status(h)["state"]

    def test_a_run_tool_acted(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        h = _built(harness, tmp_path, _call(tool_module.START_RUN_TOOL_NAME, task="fix"), core=core)
        h.app.controls().chat(runs_base.TYPED_ASK)
        _drain(h)
        assert len(core.submits) == 1
        assert h.decider.claim_requests() == []
        assert _status(h)["asked"] == 0

    def test_a_run_tool_acted_in_a_spoken_turn(self, harness: Any, tmp_path: Path) -> None:
        """The lane's record of tool calls is per thread: the spoken turn's loop and the
        hand-over to the check run on the same one (second-opinion review, 2026-12-15)."""
        core = FakeCore()
        h = _built(
            harness,
            tmp_path,
            _call(tool_module.START_RUN_TOOL_NAME, task="fix"),
            _says(CLAIM),
            core=core,
        )
        h.app.run_turn(runs_base.ASK)
        _drain(h)
        assert len(core.submits) == 1
        assert h.decider.claim_requests() == []
        assert _corrections(h) == []

    def test_a_run_tool_was_refused(self, harness: Any, tmp_path: Path) -> None:
        h = _built(
            harness,
            tmp_path,
            _call(tool_module.STOP_RUN_TOOL_NAME),
            _says(CLAIM),
        )
        h.app.controls().chat("stop it")
        _drain(h)
        assert h.app.status()["runs"]["tool_refusals"]  # the stop was refused (no run)
        assert h.decider.claim_requests() == []

    def test_a_chosen_silence(self, harness: Any, tmp_path: Path) -> None:
        silent = _call(silence.STAY_SILENT_TOOL_NAME, reason="nothing to add")
        h = _built(harness, tmp_path, silent)
        h.app.controls().chat(TYPED)
        _drain(h)
        assert _status(h)["asked"] == 0

    def test_a_mesh_turn(self, harness: Any, tmp_path: Path, ircd: FakeIrcd) -> None:
        mesh = mesh_base._lane(tmp_path, make_config(ircd))
        h = _built(harness, tmp_path, _says(CLAIM), mesh=mesh)
        h.app.start()
        try:
            mesh_base._registered(h)
            ircd.push(f":{mesh_base.AGENT}!a@127.0.0.1 PRIVMSG #general :{mesh_base.MENTION}")
            mesh_base.wait_for(lambda: h.script.calls)
            mesh_base.wait_for(lambda: h.events(REPLY))
            time.sleep(0.3)  # what a queued check would take with the worker running
            assert _status(h)["asked"] == 0
            assert _corrections(h) == []
        finally:
            h.app.close(deadline=2.0)

    def test_a_turn_the_daemon_started(self, harness: Any, tmp_path: Path) -> None:
        w = arrival_base._world(harness, tmp_path)
        conversation = w.live()  # an operator turn: the check below starts after it
        w.app._run_claims = C.ClaimCheck(Decider(), enabled=True, lane_on=True)
        w.script.steps.append(_says(CLAIM))
        w.arrive(conversation=conversation)
        w.h.clear()
        assert w.tick() == "replied"
        assert w.replies()[0]["text"] == CLAIM  # the daemon-started turn claimed it
        assert w.app._run_claims.waiting() == 0
        assert w.app._run_claims.status()["asked"] == 0


# ── a claim, and its correction ─────────────────────────────────────────────────────


class TestTheCorrection:
    def test_a_typed_claim_gets_one_row_and_one_event(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        answer = h.app.controls().chat(TYPED)
        assert answer["reply"] == CLAIM  # the reply itself is unchanged
        _drain(h)
        (event,) = _corrections(h)
        assert event["text"] == HEBREW
        assert event[C.CORRECTION_FIELD] == C.CORRECTION_RUN_CLAIM
        assert event["typed"] is True
        assert event[C.CORRECTS_FIELD] == answer[history_module.TURN_REF_FIELD]
        assert event["conversation"] == str(h.app._session.session_id)
        turns = _turns(h)
        assert [t["text"] for t in turns[-2:]] == [CLAIM, HEBREW]
        assert turns[-1]["role"] == "assistant"
        assert turns[-1][history_module.CORRECTION_FIELD] == C.CORRECTION_RUN_CLAIM
        assert turns[-2][history_module.CORRECTION_FIELD] is None
        status = _status(h)
        assert status["claims"] == 1
        assert status["corrections_written"] == 1
        assert C.RUN_CLAIM_CORRECTED in h.ledger_codes()

    def test_once_per_reply(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        _drain(h)
        _drain(h)
        assert len(_corrections(h)) == 1
        assert len(h.decider.claim_requests()) == 1

    def test_the_reply_reaches_the_decider_only_in_its_block(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        _drain(h)
        (body,) = h.decider.claim_requests()
        assert body == C.request_body(CLAIM)
        assert TYPED not in str(body)  # never the operator's words

    def test_a_spoken_claim(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.run_turn(TYPED)
        _drain(h)
        (event,) = _corrections(h)
        assert event["typed"] is False
        assert event[C.CORRECTS_FIELD] == _turns(h)[-2][history_module.TURN_REF_FIELD]
        assert _turns(h)[-1]["text"] == HEBREW

    def test_a_spoken_correction_is_one_reply_event(self, harness: Any, tmp_path: Path) -> None:
        """Its words are spoken without the voice publishing each sentence again (review
        finding 1): the marked event is the only ``reply`` that carries them."""
        h = _built(harness, tmp_path, _says(CLAIM))
        assert h.app._live_voice_on()
        h.app.run_turn(TYPED)
        h.clear()
        _drain(h)
        for _ in range(20):
            if _status(h)["spoken"]:
                break
            h.app._run_claims.pump()
        assert _status(h)["spoken"] == {C.SPOKEN: 1}
        (only,) = [e.data for e in h.events(REPLY)]  # the turn's own reply came before clear()
        assert only["text"] == HEBREW
        assert only[C.CORRECTION_FIELD] == C.CORRECTION_RUN_CLAIM

    @pytest.mark.parametrize(
        ("decider", "counter"),
        [
            (Decider(claims=0.3), "clear"),
            (Decider(code=DECIDER_TIMEOUT), "undecided"),
        ],
    )
    def test_clear_or_undecided_writes_nothing(
        self, harness: Any, tmp_path: Path, decider: Decider, counter: str
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), decider=decider)
        h.app.controls().chat(TYPED)
        _drain(h)
        assert _corrections(h) == []
        assert [t["text"] for t in _turns(h)][-1] == CLAIM
        assert _status(h)[counter] == 1


# ── off the reply path, and the worker ──────────────────────────────────────────────


class TestTheWorker:
    def test_a_slow_decider_does_not_delay_the_turn(self, harness: Any, tmp_path: Path) -> None:
        gate = threading.Event()
        h = _built(harness, tmp_path, _says(CLAIM), decider=Decider(gate=gate))
        h.app.start()
        try:
            started = time.monotonic()
            answer = h.app.controls().chat(TYPED)
            took = time.monotonic() - started
            assert answer["reply"] == CLAIM
            assert took < 2.0  # the decider is blocked for 5 s
            mesh_base.wait_for(lambda: h.decider.claim_requests())
        finally:
            gate.set()
            h.app.close(deadline=2.0)

    def test_the_worker_corrects_and_stops_with_the_daemon(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.start()
        try:
            assert _status(h)["worker"] == "running"
            h.app.controls().chat(TYPED)
            mesh_base.wait_for(lambda: _corrections(h))
        finally:
            h.app.close(deadline=2.0)
        assert _status(h)["worker"] == "stopped"

    def test_no_worker_while_off(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, on=False)
        h.app.start()
        try:
            assert _status(h)["worker"] == "stopped"
        finally:
            h.app.close(deadline=2.0)


class TestConfig:
    @pytest.mark.parametrize(
        ("value", "on", "valid"), [("on", True, True), ("bogus", False, False)]
    )
    def test_the_environment(
        self, monkeypatch: pytest.MonkeyPatch, value: str, on: bool, valid: bool
    ) -> None:
        monkeypatch.setenv(C.ENV_RUN_CLAIM_CHECK, value)
        config = app_module._config_from_env(
            dataclasses.replace(app_module.RealtimeConfig()), None, None
        )
        assert config.run_claim_check is on
        assert config.run_claim_check_valid is valid

    def test_status_beside_the_gate(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path)
        status = h.app.status()
        assert "run_claims" in status
        assert "gate" in status["runs"]
        assert status["run_claims"]["threshold"] == C.CLAIM_THRESHOLD
        assert gate_module.ASKED_THRESHOLD == status["runs"]["gate"]["asked_threshold"]


__all__ = ["CLAIM", "TYPED", "_built", "_correction", "_says"]
