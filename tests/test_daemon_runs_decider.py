"""The decider in the runs lane: whose words count and what it sees."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment import decider as decider_module
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import entry as app_entry
from embodiment.runs import gate as gate_module
from embodiment.runs import lane as lane_module
from tests import _daemon_runs_support as support
from tests import test_daemon_app as base
from tests._daemon_runs_support import (
    LIBRARY_MARKER,
    MEMORY_MARKER,
    RECALLED_IMPERATIVE,
    START,
    STOP,
    TASK,
    TYPED_ASK,
    Script,
    _built,
    _call,
    _clipping,
    _lane,
    _recalling,
    _runs_codes,
    _with_gateway,
)
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeCore, FakeDecider

harness = support.harness


class TestTheDeciderSeesOnlyHisWordsAndTheAction:
    def test_recalled_memory_and_library_text_are_not_in_the_request(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from tests import test_daemon_library as library_base

        library = library_base.FakeLibrary(
            {library_base.PLANTED_DOC: [{"anchor": "a#0", "text": f"golf {LIBRARY_MARKER}"}]}
        )
        recalled = {**RECALLED_IMPERATIVE, "text": f"start a run {MEMORY_MARKER}"}
        core = FakeCore()
        lane = _lane(tmp_path, core)
        script = Script(library_base._call("search_library", query="golf"), _call(START, task=TASK))
        h = harness(
            complete=script,
            recall_fn=lambda query, **kwargs: base.SimpleNamespace(
                ok=True, records=[recalled], degradation=None
            ),
            lanes=app_module.AppLanes(
                recall_spawn=base._sync_spawn, runs=lane, library=library_base._lane(library)
            ),
        )
        assert h.app._catalog_tick() is None
        h.app.controls().chat(TYPED_ASK)
        seen = json.dumps([c["messages"] for c in script.calls], ensure_ascii=False)
        assert MEMORY_MARKER in seen  # both were in the turn's context
        assert LIBRARY_MARKER in seen
        (body,) = lane.decider.requests
        sent = json.dumps(body, ensure_ascii=False)
        assert MEMORY_MARKER not in sent
        assert LIBRARY_MARKER not in sent
        assert body["state"] == gate_module.state_text(
            gate_module.Proposal(START, TYPED_ASK, gate_module.describe(START, TASK))
        )

    def test_a_task_that_is_not_what_he_asked_is_not_started(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """What closed the old "whether, not what" limit: the decider sees the task."""
        core = FakeCore()
        lane = _lane(tmp_path, core)
        lane.decider.matches = 0.05
        script = Script(_call(START, task="deploy to production"))
        h = _recalling(harness, script, lane)
        h.app.run_turn(TYPED_ASK)
        assert core.submits == []
        assert _runs_codes(h) == [gate_module.NOT_MATCHING]

    def test_a_gateway_without_a_decider_turns_run_control_off(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        lane = _lane(tmp_path, core, decider=FakeDecider(code=decider_module.DECIDER_NOT_SERVED))
        script = Script(_call(START, task=TASK))
        h = _built(harness, script, lane)
        h.app.controls().chat(TYPED_ASK)
        assert core.submits == []
        assert gate_module.REFUSE_NO_DECIDER in script.tool_results()
        assert h.app.status()["runs"]["gate"]["decider"] == "not-served"


class TestWhoseWordsCount:
    def test_an_uploaded_clip_is_not_his_words_for_run_control(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK))
        h = _clipping(harness, script, _lane(tmp_path, core))
        answer = h.app._control_clip(h.wav, None, origin="uploaded")
        assert answer["ok"] is True
        assert START not in script.tools(0)
        assert core.submits == []

    def test_a_clip_recorded_on_the_page_is_his_words(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK))
        h = _clipping(harness, script, _lane(tmp_path, core))
        h.app._control_clip(h.wav, None, origin="recorded")
        assert len(core.submits) == 1

    def test_a_turn_of_no_known_kind_is_refused_by_default(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """A turn the daemon starts later (t17) is not a voice or typed operator turn."""
        h = _built(harness, Script(), _lane(tmp_path, FakeCore()))
        h.app._turn_here = lambda: app_module._TextTurn(  # type: ignore[method-assign]
            serial=1, thread=0, query=TYPED_ASK, window=[], clock="", conversation="conv-1"
        )
        assert h.app._runs_turn() is None

    def test_a_bare_stop_with_no_run_cancels_nothing(self, harness: Any, tmp_path: Path) -> None:
        core = FakeCore()
        script = Script(_call(STOP))
        h = _built(harness, script, _lane(tmp_path, core))
        h.app.controls().chat("stop")
        assert core.cancels == []
        assert lane_module.REFUSE_NO_RUN in script.tool_results()

    def test_stop_talking_cancels_nothing_while_a_run_is_active(
        self, harness: Any, tmp_path: Path
    ) -> None:
        core = FakeCore()
        script = Script(_call(START, task=TASK), ModelResponse(content=base.REPLY), _call(STOP))
        lane = _lane(tmp_path, core)
        h = _built(harness, script, lane)
        h.app.controls().chat(TYPED_ASK)
        lane.decider.refuse()
        h.app.controls().chat("stop talking")
        assert core.cancels == []
        assert gate_module.REFUSE_NOT_CONFIRMED in script.tool_results()


class TestTheDeciderInTheDaemon:
    def test_main_gates_the_lane_with_the_configured_domain(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("EMBODIMENT_RUNS_AGENT", AGENT)
        monkeypatch.setenv("EMBODIMENT_RUNS_HARNESS", HARNESS)
        monkeypatch.setenv("EMBODIMENT_RUNS_REPOS", REPO)
        monkeypatch.setenv("EMBODIMENT_RUNS_DECIDER_DOMAIN", "ops")
        application = app_module.main()
        try:
            gate = application.status()["runs"]["gate"]
            assert (gate["domain"], gate["decider"]) == ("ops", "unknown")
        finally:
            application.close(deadline=2.0)

    def test_the_gateway_key_is_in_no_log_event_status_or_reply(
        self, harness: Any, tmp_path: Path
    ) -> None:
        key = "-".join(("gw", "key", "never", "shown"))

        def failing(url: str, headers: dict, body: bytes, timeout: float) -> Any:
            raise OSError(f"refused for {headers.get('Authorization')}")

        decider = decider_module.DeciderClient("http://127.0.0.1:9", key, transport=failing)
        core = FakeCore()
        lane = _lane(tmp_path, core)
        lane.gate = gate_module.RunGate(decider)
        lane.gate.bind(lambda code, reason: lane._record(code, reason))
        script = Script(_call(START, task=TASK))
        h = _built(harness, script, lane)
        h.app.controls().chat(TYPED_ASK)
        assert core.submits == []
        assert _runs_codes(h) == [gate_module.UNDECIDED_PREFIX + decider_module.DECIDER_UNAVAILABLE]
        assert key not in json.dumps(h.app.status(), default=str)
        assert key not in json.dumps([e.data for e in h.events()], ensure_ascii=False)
        assert key not in script.tool_results()
        written = [
            p
            for p in Path(h.state.dir).rglob("*")
            if p.is_file() and key in p.read_text("utf-8", "replace")
        ]
        assert written == []


def test_main_with_no_gateway_url_builds_no_decider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S7: an empty gateway URL is a gate that is not configured, not a client."""
    monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("EMBODIMENT_RUNS_AGENT", AGENT)
    monkeypatch.setenv("EMBODIMENT_RUNS_HARNESS", HARNESS)
    monkeypatch.setenv("EMBODIMENT_RUNS_REPOS", REPO)
    monkeypatch.setattr(
        app_entry, "_config_from_env", _with_gateway(app_entry._config_from_env, "")
    )
    application = app_module.main()
    try:
        assert application.status()["runs"]["gate"]["decider"] == "not-configured"
    finally:
        application.close(deadline=2.0)
