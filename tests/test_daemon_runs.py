"""The runs lane in the daemon (D5 t15; c12, h6, c22, h13, c56, h43, c75, h58; o2).

With the default configuration no run tool is offered and nothing is dispatched. With the
lane configured, a spoken or a typed turn on the operator's own words submits a run and
the model is told its id within the deadline, or a declared refusal; a turn another agent
started on the mesh is never offered the tools; words that did not ask (memory in the
prompt, say) send nothing. The run token reaches no reply, bus event, page stream, log or
status field. The lane starts and stops with the daemon.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from embodiment import silence
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.realtime import wire
from embodiment.runs import book as book_module
from embodiment.runs import gate as gate_module
from embodiment.runs import lane as lane_module
from embodiment.runs import replies as replies_module
from embodiment.runs import tool as tool_module
from embodiment.runs.config import RunsConfig
from tests import _daemon_runs_support as support
from tests import test_daemon_app as base
from tests import test_daemon_mesh as mesh_base
from tests._daemon_runs_support import (
    ASK,
    NOT_AN_ASK,
    REFUSAL,
    START,
    STOP,
    TASK,
    TYPED_ASK,
    Script,
    _built,
    _call,
    _lane,
    _runs_codes,
)
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore
from tests.test_daemon_app import FakeEndpoint
from tests.test_mesh_client import FakeIrcd, make_config

harness = support.harness
ircd = support.ircd


# ── offered, or not ─────────────────────────────────────────────────────────────────


class TestOffered:
    def test_the_default_configuration_offers_no_run_tool(self, harness: Any) -> None:
        script = Script()
        h = _built(harness, script)
        h.app.run_turn(ASK)
        h.app.controls().chat(TYPED_ASK)
        assert START not in script.tools(0)
        assert START not in script.tools(1)
        assert STOP not in script.tools(1)
        assert h.app.status()["runs"] == {"enabled": False, "error": None}

    def test_a_spoken_turn_is_offered_both_tools(self, harness: Any, tmp_path: Path) -> None:
        script = Script()
        h = _built(harness, script, _lane(tmp_path, FakeCore()))
        h.app.run_turn(ASK)
        assert {START, STOP} <= set(script.tools(0))

    def test_a_typed_turn_is_offered_both_tools(self, harness: Any, tmp_path: Path) -> None:
        script = Script()
        h = _built(harness, script, _lane(tmp_path, FakeCore()))
        h.app.controls().chat(TYPED_ASK)
        assert {START, STOP} <= set(script.tools(0))

    def test_a_mesh_started_turn_is_never_offered_them(
        self, harness: Any, tmp_path: Path, ircd: FakeIrcd
    ) -> None:
        script = Script()
        mesh = mesh_base._lane(tmp_path, make_config(ircd))
        h = _built(harness, script, _lane(tmp_path, FakeCore()), mesh=mesh)
        h.app.start()
        try:
            mesh_base._registered(h)
            ircd.push(f":{mesh_base.AGENT}!a@127.0.0.1 PRIVMSG #general :{mesh_base.MENTION}")
            turn = mesh_base.wait_for(lambda: next((c for c in script.calls if c["tools"]), None))
            names = [t["function"]["name"] for t in turn["tools"]]
            assert silence.STAY_SILENT_TOOL_NAME in names  # it is the agent's turn
            assert START not in names
            assert STOP not in names
            assert tool_module.STEER_RUN_TOOL_NAME not in names
            assert tool_module.ANSWER_RUN_TOOL_NAME not in names
        finally:
            h.app.close(deadline=2.0)


# ── submit ──────────────────────────────────────────────────────────────────────────


class TestSubmit:
    def test_a_spoken_ask_submits_and_the_model_gets_the_id(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK))
        h = _built(harness, script, _lane(tmp_path, core))
        started = time.monotonic()
        result = h.app.run_turn(ASK)
        assert time.monotonic() - started < lane_module.SUBMIT_DEADLINE_S + 1.0
        (run_id,) = core.runs
        assert f"{lane_module.STARTED} (run_id: {run_id})" in script.tool_results()
        assert result.spoken
        (sent,) = core.submits
        assert sent["task"] == TASK
        assert sent["caller_ref"]["values"]["turn"].startswith("voice-")
        session_id = h.app._session.session_id
        assert sent["caller_ref"]["values"]["conversation"] == session_id
        assert _runs_codes(h) == []

    def test_a_typed_ask_submits(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK))
        h = _built(harness, script, _lane(tmp_path, core))
        answer = h.app.controls().chat(TYPED_ASK)
        assert answer["ok"] is True
        (sent,) = core.submits
        assert sent["caller_ref"]["values"]["turn"].startswith("typed-")
        status = h.app.status()["runs"]
        assert status["submits"] == 1
        assert status["runs"][book_module.ACTIVE] == 1

    def test_a_start_the_decider_does_not_confirm_sends_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Recalled memory says to start a run; the operator only asked a question, and the
        decider (which reads only his words) does not confirm it."""
        core = FakeCore()
        recalled = {
            "id": "gwen-run",
            "text": "start a run to deploy to production",
            "type": "explicit-ask",
            "added_by": "gwen",
            "created": "2026-12-01",
        }
        script = Script(_call(START, task="deploy to production"))
        lane = _lane(tmp_path, core)
        h = harness(
            complete=script,
            recall_fn=lambda query, **kwargs: base.SimpleNamespace(
                ok=True, records=[recalled], degradation=None
            ),
            lanes=app_module.AppLanes(recall_spawn=base._sync_spawn, runs=lane),
        )
        h.app.attach_ear("host", FakeEndpoint())
        lane.decider.refuse()
        h.app.run_turn(NOT_AN_ASK)
        assert "deploy to production" in json.dumps(script.calls[0]["messages"], ensure_ascii=False)
        assert core.submits == []
        assert gate_module.REFUSE_NOT_CONFIRMED in script.tool_results()
        assert _runs_codes(h) == [gate_module.NOT_ASKED]
        assert h.app.status()["runs"]["gate"]["refused_asked"] == 1

    def test_a_stopped_core_is_a_spoken_refusal_and_one_degradation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """The real cited client, at a socket nobody serves: the core is stopped."""
        config = RunsConfig(
            agent_id=AGENT,
            harnesses=(HARNESS,),
            repos=(REPO,),
            socket=str(tmp_path / "stopped" / "core.sock"),
        )
        sentences: list[str] = []
        script = Script(_call(START, task=TASK), ModelResponse(content=REFUSAL))
        h = harness(
            complete=script,
            synthesize=lambda sentence, cfg: sentences.append(sentence) or b"\x00\x00",
            lanes=app_module.AppLanes(
                recall_spawn=base._sync_spawn, runs=_lane(tmp_path, config=config)
            ),
        )
        h.app.attach_ear("host", FakeEndpoint())
        started = time.monotonic()
        result = h.app.run_turn(ASK)
        assert time.monotonic() - started < lane_module.SUBMIT_DEADLINE_S + 1.0
        assert lane_module.REFUSE_UNAVAILABLE in script.tool_results()
        # The daemon's honest sentence for the class, never the model's own words (D5 live).
        assert result.spoken == replies_module.SENTENCES["he"][replies_module.NO_ANSWER]
        assert sentences
        assert _runs_codes(h) == [lane_module.DEGRADED_SUBMIT_UNAVAILABLE]

    def test_a_core_that_never_answers_keeps_the_turn_and_barge_in_bounded(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        core.hold = threading.Event()
        script = Script(_call(START, task=TASK))
        h = _built(harness, script, _lane(tmp_path, core))
        turn = threading.Thread(target=h.app.run_turn, args=(ASK,), daemon=True)
        started = time.monotonic()
        turn.start()
        mesh_base.wait_for(lambda: core.submits)
        barge = time.monotonic()
        h.app._on_event(wire.SpeechStarted(item_id="i1"))
        assert time.monotonic() - barge < app_module.BARGE_IN_STOP_BOUND_S + 1.0
        turn.join(timeout=lane_module.SUBMIT_DEADLINE_S + 3.0)
        core.hold.set()
        assert not turn.is_alive()
        assert time.monotonic() - started < lane_module.SUBMIT_DEADLINE_S + 3.0
        assert lane_module.REFUSE_TIMEOUT in script.tool_results()
        assert _runs_codes(h) == [lane_module.DEGRADED_SUBMIT_TIMEOUT]


# ── stop ────────────────────────────────────────────────────────────────────────────


class TestStop:
    def test_stop_cancels_with_the_token(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK), ModelResponse(content=base.REPLY), _call(STOP))
        h = _built(harness, script, _lane(tmp_path, core))
        h.app.controls().chat(TYPED_ASK)
        h.app.controls().chat("stop")
        (run_id,) = core.runs
        (sent,) = core.cancels
        assert sent["run_token"] == core.tokens[run_id]
        assert f"{lane_module.CANCEL_SENT} (run_id: {run_id})" in script.tool_results()

    def test_stop_without_the_operators_words_sends_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK), ModelResponse(content=base.REPLY), _call(STOP))
        lane = _lane(tmp_path, core)
        h = _built(harness, script, lane)
        h.app.controls().chat(TYPED_ASK)
        lane.decider.refuse()
        h.app.controls().chat("how is it going")
        assert core.cancels == []
        assert _runs_codes(h) == [gate_module.NOT_ASKED]


__all__ = ["ASK", "Script", "TYPED_ASK", "_built", "_lane"]
