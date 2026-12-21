"""The run token is scrubbed; lifecycle, run controls and replies after a tool."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.bus import DEGRADED_SECRET_REDACTED, Bus
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.runs import book as book_module
from embodiment.runs import replies as replies_module
from tests import _daemon_runs_support as support
from tests import _http_server_support as http_base
from tests import test_daemon_app as base
from tests import test_daemon_mesh as mesh_base
from tests._daemon_runs_support import (
    ANSWER,
    ANSWER_TOOL,
    ASK,
    CLAIM,
    CONFIRMATION_EN,
    CONFIRMATION_HE,
    SILENT_REPLY,
    START,
    STEER,
    STEER_TOOL,
    STOP,
    TASK,
    TYPED_ASK,
    Script,
    _built,
    _call,
    _lane,
    start_for,
)
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore

harness = support.harness


# ── the token is a secret ───────────────────────────────────────────────────────────


class TestTheTokenIsScrubbed:
    def _leaky(self, core: FakeCore) -> Any:
        """A model that echoes the run's token back in its reply."""

        def leak(messages: list[dict[str, Any]]) -> ModelResponse:
            (token,) = core.tokens.values()
            return ModelResponse(content=f"{base.REPLY} {token}")

        return leak

    def test_a_reply_that_carries_the_token_is_scrubbed(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK), self._leaky(core))
        h = _built(harness, script, _lane(tmp_path, core))
        answer = h.app.controls().chat(TYPED_ASK)
        (token,) = core.tokens.values()
        assert token not in answer["reply"]
        assert app_module.REPLY_REDACTED in answer["reply"]
        assert token not in json.dumps([e.data for e in h.events()], ensure_ascii=False)
        assert h.app.status()["replies_scrubbed"] == 1

    def test_an_event_that_carries_the_token_is_refused(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        h = _built(harness, Script(_call(START, task=TASK)), _lane(tmp_path, core))
        h.app.controls().chat(TYPED_ASK)
        (token,) = core.tokens.values()
        h.clear()
        h.app._publish("state", {"component": "runs", "status": token})
        assert h.events("state") == []
        assert DEGRADED_SECRET_REDACTED in h.app.status()["bus"]["degradation_counts"]

    def test_the_token_is_in_no_status_and_no_file_but_the_run_book(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK), self._leaky(core))
        h = _built(harness, script, _lane(tmp_path, core))
        h.app.run_turn(ASK)
        (token,) = core.tokens.values()
        assert token not in json.dumps(h.app.status(), default=str)
        written = [
            p
            for p in Path(h.state.dir).rglob("*")
            if p.is_file() and token in p.read_text("utf-8", "replace")
        ]
        assert written == []
        book_file = tmp_path / "book" / book_module.RUNS_NAME
        assert token in book_file.read_text("utf-8")

    def test_the_page_stream_drops_an_event_carrying_a_token_added_later(self) -> None:
        bus = Bus()
        built = http_base.build(bus=bus, redact=())
        token = "-".join(("tok", "page", "stream"))
        try:
            built.server.add_redaction(token)
            conn, response = built.open_stream()
            bus.publish("state", {"component": token, "status": "leaking"})
            bus.publish("state", {"component": "voice", "status": "listening"})
            captured = http_base.read_until(response, "listening", seconds=3.0)
            response.close()
            conn.close()
            assert "listening" in captured
            assert token not in captured
            assert built.server.status()["events_dropped_for_secret"] == 1
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_the_daemon_hands_a_new_token_to_the_page_server(
        self, harness: Any, tmp_path: Path
    ) -> None:
        added: list[str] = []
        h = _built(harness, Script(_call(START, task=TASK)), _lane(tmp_path, FakeCore()))
        h.app._server = base.SimpleNamespace(add_redaction=added.append)
        h.app.controls().chat(TYPED_ASK)
        assert len(added) == 1


# ── the daemon's lifecycle ──────────────────────────────────────────────────────────


class TestLifecycle:
    def test_start_runs_the_lane_and_close_stops_it(self, harness: Any, tmp_path: Path) -> None:
        lane = _lane(tmp_path, FakeCore(), poll_s=30.0)
        h = _built(harness, Script(), lane)
        h.app.start()
        mesh_base.wait_for(lambda: h.app.status()["runs"]["lane"] == "running")
        started = time.monotonic()
        report = h.app.close(deadline=2.0)
        assert time.monotonic() - started < 2.5
        assert report.runs_stopped is True
        assert "runs" not in report.unfinished
        assert lane.status()["lane"] == "stopped"

    def test_main_reads_the_lane_from_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("EMBODIMENT_RUNS_AGENT", AGENT)
        monkeypatch.setenv("EMBODIMENT_RUNS_HARNESS", HARNESS)
        monkeypatch.setenv("EMBODIMENT_RUNS_REPOS", REPO)
        monkeypatch.setenv("EMBODIMENT_RUNS_SOCKET", str(tmp_path / "none.sock"))
        application = app_module.main()
        try:
            status = application.status()["runs"]
            assert status["enabled"] is True
            assert status["agent"] == AGENT
            assert application._arrivals is not None
        finally:
            application.close(deadline=2.0)

    def test_main_with_a_partial_set_is_off_and_recorded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("EMBODIMENT_RUNS_AGENT", AGENT)
        application = app_module.main()
        try:
            assert application.status()["runs"] == {
                "enabled": False,
                "error": "runs-config-incomplete",
            }
            assert application._runs is None
            codes = [r.code for r in application._state.ledger.read_all()]
            assert "runs-config-incomplete" in codes
        finally:
            application.close(deadline=2.0)


class TestRunControlsInTheDaemon:
    def test_the_run_routes_are_bound_with_the_lane(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, Script(), _lane(tmp_path, FakeCore()))
        controls = h.app.controls()
        assert controls.runs_list is not None
        assert controls.run_answer is not None
        assert controls.arrivals_seen is not None

    def test_the_run_routes_are_unbound_without_the_lane(self, harness: Any) -> None:
        controls = _built(harness, Script()).app.controls()
        assert controls.runs_list is None
        assert controls.run_steer is None

    def test_a_turn_is_offered_steer_and_answer(self, harness: Any, tmp_path: Path) -> None:
        script = Script()
        h = _built(harness, script, _lane(tmp_path, FakeCore()))
        h.app.run_turn(ASK)
        assert {START, STOP, STEER, ANSWER} <= set(script.tools(0))

    def test_a_spoken_answer_reaches_the_waiting_question(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK), ModelResponse(content=base.REPLY))
        h = _built(harness, script, _lane(tmp_path, core))
        h.app.run_turn(ASK)
        (run_id,) = core.runs
        question = core.ask(run_id, 1, "Which colour?")
        script.steps.append(_call(ANSWER, answer="teal"))
        h.app.run_turn("teal")
        (sent,) = core.answers
        assert sent["question_id"] == question
        assert sent["answer"] == "teal"

    def test_status_counts_the_unseen_arrivals(self, harness: Any, tmp_path: Path) -> None:
        lane = _lane(tmp_path, FakeCore())
        lane.arrivals.add("a1", "normal", "run", "done", time.time())
        h = _built(harness, Script(), lane)
        assert h.app.status()["runs"]["unseen_arrivals"] == 1


class TestAToolRoundTheModelSaidNothingAfter:
    def test_a_started_run_is_confirmed_not_apologised(self, harness: Any, tmp_path: Path) -> None:
        script = Script(_call(START, task=TASK), SILENT_REPLY)
        h = _built(harness, script, _lane(tmp_path, FakeCore()))
        assert h.app.run_turn(ASK).spoken == CONFIRMATION_HE

    def test_a_typed_start_is_confirmed_too(self, harness: Any, tmp_path: Path) -> None:
        script = Script(_call(START, task=TASK), SILENT_REPLY)
        h = _built(harness, script, _lane(tmp_path, FakeCore()))
        answer = h.app.controls().chat(TYPED_ASK)
        assert answer["reply"] in (CONFIRMATION_HE, CONFIRMATION_EN)

    def test_a_refused_start_is_the_apology_not_a_confirmation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        core.down = True
        script = Script(_call(START, task=TASK), SILENT_REPLY)
        h = _built(harness, script, _lane(tmp_path, core))
        spoken = h.app.run_turn(ASK).spoken
        assert spoken not in (CONFIRMATION_HE, CONFIRMATION_EN)
        assert spoken

    def test_a_sent_stop_is_confirmed(self, harness: Any, tmp_path: Path) -> None:
        script = Script(
            _call(START, task=TASK), ModelResponse(content=base.REPLY), _call(STOP), SILENT_REPLY
        )
        h = _built(harness, script, _lane(tmp_path, FakeCore()))
        h.app.run_turn(ASK)
        assert (
            h.app.run_turn("תעצרי").spoken
            == app_module.TOOL_CONFIRMATION[app_module.RUN_SENT_CONFIRMATION]
        )


class TestTheReplyAfterARefusedRunTool:
    def _reply(self, harness: Any, tmp_path: Path, *steps: Any, **lane_kwargs: Any) -> Any:
        core = FakeCore()
        lane = _lane(tmp_path, core, **lane_kwargs)
        h = _built(harness, Script(*steps, ModelResponse(content=CLAIM)), lane)
        return h, lane, core

    def test_no_question_waiting_is_the_which_sentence(self, harness: Any, tmp_path: Path) -> None:
        h, _, _ = self._reply(harness, tmp_path, _call(ANSWER_TOOL, choices=["ירוק"]))
        reply = h.app.controls().chat("ירוק")["reply"]
        assert reply == replies_module.SENTENCES["he"][replies_module.WHICH]

    def test_a_gate_refusal_is_the_not_confirmed_sentence(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, lane, core = self._reply(harness, tmp_path, _call(START, task=TASK))
        lane.decider.refuse()
        reply = h.app.controls().chat("nice weather")["reply"]
        assert reply == replies_module.SENTENCES["he"][replies_module.NOT_CONFIRMED]
        assert core.submits == []

    def test_a_steer_not_confirmed_in_time_has_its_own_sentence(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, lane, core = self._reply(
            harness,
            tmp_path,
            ModelResponse(content=base.REPLY),
            _call(STEER_TOOL, message="use the other branch"),
            submit_deadline=0.2,
        )
        h.app.controls().chat("hello")  # the live conversation exists now
        start_for(lane, h)
        hold = threading.Event()
        inner = core.steer
        core.steer = lambda *a, **k: hold.wait(5) and inner(*a, **k)  # type: ignore[method-assign]
        reply = h.app.controls().chat("tell it to use the other branch")["reply"]
        hold.set()
        assert reply == replies_module.SENTENCES["he"][replies_module.SENT_NOT_CONFIRMED]

    def test_an_english_persona_gets_the_english_sentence(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, _, _ = self._reply(harness, tmp_path, _call(ANSWER_TOOL, choices=["green"]))
        h.app.personas.create(persona_id="ada", name="Ada", language="en")
        h.app.set_conversation_persona("ada")
        reply = h.app.controls().chat("green")["reply"]
        assert reply == replies_module.SENTENCES["en"][replies_module.WHICH]

    def test_an_acting_call_keeps_the_models_words(self, harness: Any, tmp_path: Path) -> None:
        h, _, core = self._reply(harness, tmp_path, _call(START, task=TASK))
        assert h.app.controls().chat(TYPED_ASK)["reply"] == CLAIM
        assert core.submits


class TestTheWaitingLine:
    def test_a_waiting_question_names_its_run_and_the_only_way_to_answer(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        lane = _lane(tmp_path, core)
        script = Script()
        h = _built(harness, script, lane, arrivals=lane.arrivals)
        h.app.controls().chat("hello")  # the live conversation exists now
        conversation = h.app._session.session_id
        run_id = start_for(lane, h)
        lane.arrivals.add(
            f"run:{run_id}:2",
            "urgent",
            "run",
            "which colour?",
            time.time(),
            origin="run",
            conversation_id=conversation,
            run_id=run_id,
            kind="question",
        )
        h.app.controls().chat("ירוק")
        prompt = json.dumps(script.calls[-1]["messages"], ensure_ascii=False)
        assert replies_module.waiting_line([run_id], "he") in prompt

    def test_no_waiting_question_adds_no_line(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        lane = _lane(tmp_path, core)
        script = Script()
        h = _built(harness, script, lane, arrivals=lane.arrivals)
        h.app.controls().chat("hello")
        prompt = json.dumps(script.calls[-1]["messages"], ensure_ascii=False)
        assert "answer_run;" not in prompt
