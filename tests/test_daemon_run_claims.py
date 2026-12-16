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
from typing import Any, Optional

import pytest

from embodiment import silence
from embodiment import turn as turn_module
from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import app as app_module
from embodiment.daemon import history as history_module
from embodiment.daemon.app import AppConfig
from embodiment.decider import DECIDER_TIMEOUT, DeciderAnswer, DeciderClient
from embodiment.http import server as http_server
from embodiment.runs import claims as claims_module
from embodiment.runs import gate as gate_module
from embodiment.runs import replies as replies_module
from embodiment.runs import tool as tool_module
from tests import test_daemon_app as base
from tests import test_daemon_arrival_turns as arrival_base
from tests import test_daemon_mesh as mesh_base
from tests import test_daemon_runs as runs_base
from tests.runs_fakes import FakeCore
from tests.test_daemon_app import FakeEndpoint
from tests.test_mesh_client import FakeIrcd, make_config

harness = base.harness
ircd = mesh_base.ircd

C = claims_module
CLAIM = "I started a run to fix the failing tests."
TYPED = "fix the failing tests please"
HEBREW = replies_module.CLAIM_CORRECTION["he"]  # the built-in persona speaks Hebrew
REPLY = "reply"


class Decider:
    """The gateway's decider, faked for every question it is asked: the gate's two and the
    check's one. *claims* is the check's probability; *gate* blocks answers until set."""

    def __init__(
        self, claims: float = 0.95, code: str = "", gate: Optional[threading.Event] = None
    ) -> None:
        self.claims, self.code, self.gate = claims, code, gate
        self.requests: list[dict[str, Any]] = []
        self.domain = "general"

    def ask(self, state: str, questions: dict[str, str]) -> DeciderAnswer:
        self.requests.append(DeciderClient.request_body(state, questions))
        if self.gate is not None:
            self.gate.wait(5.0)
        if self.code:
            return DeciderAnswer(code=self.code, latency_s=0.01)
        values = {name: 0.95 for name in questions}
        if C.CLAIMS in values:
            values[C.CLAIMS] = self.claims
        return DeciderAnswer(probabilities=values, latency_s=0.3)

    def claim_requests(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if C.CLAIMS in r["questions"]]


def _says(text: str) -> ModelResponse:
    return ModelResponse(content=text)


def _call(name: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(
        content="", tool_calls=[ToolCall(id=f"call-{name}", name=name, arguments=arguments)]
    )


def _built(
    harness: Any,
    tmp_path: Path,
    *steps: Any,
    on: bool = True,
    lane: bool = True,
    decider: Optional[Decider] = None,
    core: Optional[FakeCore] = None,
    **lanes: Any,
) -> Any:
    decider = decider or Decider()
    script = runs_base.Script(*steps)
    runs = runs_base._lane(tmp_path, core or FakeCore(), decider=decider) if lane else None
    h = harness(
        complete=script,
        config=AppConfig(poll_interval_s=0.01, run_claim_check=on),
        lanes=app_module.AppLanes(
            recall_spawn=base._sync_spawn, probe_spawn=lambda job: None, runs=runs, **lanes
        ),
    )
    h.app.attach_ear("host", FakeEndpoint())
    h.clear()
    h.decider, h.script = decider, script
    return h


def _drain(h: Any) -> None:
    claims = h.app._run_claims
    while claims.waiting():
        claims.pump()


def _corrections(h: Any) -> list[dict[str, Any]]:
    return [e.data for e in h.events(REPLY) if e.data.get(C.CORRECTION_FIELD)]


def _turns(h: Any) -> list[dict[str, Any]]:
    conversation = str(h.app._session.session_id)
    return h.app._history().conversation(conversation)["turns"]


def _status(h: Any) -> dict[str, Any]:
    return h.app.status()["run_claims"]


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


def _correction(conversation: str) -> Any:
    return C.Correction(conversation, "ref-1", HEBREW, HEBREW_LATE)


class TestTheWrite:
    def test_a_held_conversation_gives_way_when_the_daemon_stops(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        conversation = str(h.app._session.session_id)
        held = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with h.app._conversation:
                held.set()
                release.wait(5.0)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(2.0)
        h.app._stopping = True
        started = time.monotonic()
        try:
            assert h.app._run_claim_write(_correction(conversation)) is None
            assert time.monotonic() - started < 1.0
        finally:
            h.app._stopping = False
            release.set()
            holder.join(2.0)

    def test_the_wait_outlasts_the_chat_routes_bound_on_a_typed_turn(self) -> None:
        assert C.WRITE_WAIT_S > http_server.DEFAULT_CHAT_TIMEOUT_S

    def test_a_turn_that_holds_the_conversation_for_40_seconds_still_gets_the_row(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Seen live (2026-12-15): the next turn took 38 s and the correction was not kept."""
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        conversation = str(h.app._session.session_id)
        held = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with h.app._conversation:
                held.set()
                release.wait(5.0)

        me = threading.get_ident()
        real = h.app._clock
        mine: list[float] = []

        def clock() -> float:
            """This thread's clock: 0, then 40 s later, when the holding turn ends."""
            if threading.get_ident() != me:
                return real()
            mine.append(0.0 if not mine else 40.0)
            if len(mine) > 1:
                release.set()
            return mine[-1]

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(2.0)
        h.app._clock = clock
        try:
            written = h.app._run_claim_write(_correction(conversation))
        finally:
            h.app._clock = real
            release.set()
            holder.join(2.0)
        assert written == HEBREW_LATE  # "ref-1" is not the last reply's reference

    def test_an_unknown_conversation_is_not_written(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path)
        assert h.app._run_claim_write(_correction("no-such-conversation")) is None


# ── the correction names the reply it corrects (review finding 2) ──────────────────

LATER = "It is sunny today."
LATER_ASK = "and the weather?"
HEBREW_LATE = replies_module.claim_correction("he", late=True)


class ByReply(Decider):
    """A claim for :data:`CLAIM` only; every other reply is clear."""

    def ask(self, state: str, questions: dict[str, str]) -> DeciderAnswer:
        answer = super().ask(state, questions)
        if C.CLAIMS in questions and json_text(CLAIM) not in state:
            return DeciderAnswer(probabilities={C.CLAIMS: 0.05}, latency_s=0.3)
        return answer


def json_text(text: str) -> str:
    import json

    return json.dumps(text, ensure_ascii=False)


def _assistant_rows(h: Any) -> list[dict[str, Any]]:
    return [t for t in _turns(h) if t["role"] == "assistant"]


class TestTheCorrectionNamesItsReply:
    def test_on_time_it_follows_its_reply_with_its_reference(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        answer = h.app.controls().chat(TYPED)
        ref = answer[history_module.TURN_REF_FIELD]
        assert isinstance(ref, str)
        assert len(ref) >= 16
        _drain(h)
        (event,) = _corrections(h)
        assert event[C.CORRECTS_FIELD] == ref
        reply, fix = _assistant_rows(h)[-2:]
        assert reply[history_module.TURN_REF_FIELD] == ref
        assert fix[history_module.CORRECTS_FIELD] == ref
        assert fix["text"] == HEBREW
        assert fix[history_module.TURN_REF_FIELD] is None

    def test_two_typed_turns_before_the_decision(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), _says(LATER), decider=ByReply())
        first = h.app.controls().chat(TYPED)
        second = h.app.controls().chat(LATER_ASK)
        assert first[history_module.TURN_REF_FIELD] != second[history_module.TURN_REF_FIELD]
        _drain(h)
        (event,) = _corrections(h)
        assert event[C.CORRECTS_FIELD] == first[history_module.TURN_REF_FIELD]
        assert event["text"] == HEBREW_LATE  # it cannot be read as correcting the later reply
        rows = _assistant_rows(h)
        assert [r["text"] for r in rows] == [CLAIM, LATER, HEBREW_LATE]
        assert rows[2][history_module.CORRECTS_FIELD] == rows[0][history_module.TURN_REF_FIELD]
        assert rows[1][history_module.TURN_REF_FIELD] == second[history_module.TURN_REF_FIELD]
        assert not any(r[history_module.CORRECTS_FIELD] == rows[1]["turn_ref"] for r in rows)
        window = h.app._session.messages()
        assert window[-1]["content"] == HEBREW_LATE  # the model's window: named, not "just now"

    def test_two_spoken_turns_before_the_decision(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), _says(LATER), decider=ByReply())
        h.app.run_turn(TYPED)
        h.app.run_turn(LATER_ASK)
        heard = [e.data for e in h.events("transcript") if e.data.get("role") == "user"]
        refs = [d[history_module.TURN_REF_FIELD] for d in heard]
        assert len(set(refs)) == 2
        _drain(h)
        (event,) = _corrections(h)
        assert event[C.CORRECTS_FIELD] == refs[0]
        assert event["text"] == HEBREW_LATE
        rows = _assistant_rows(h)
        assert [r[history_module.TURN_REF_FIELD] for r in rows[:2]] == refs
        assert rows[2][history_module.CORRECTS_FIELD] == refs[0]

    def test_the_typed_reply_event_carries_its_reference(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), on=False)
        answer = h.app.controls().chat(TYPED)
        (event,) = [e.data for e in h.events(REPLY)]
        assert event[history_module.TURN_REF_FIELD] == answer[history_module.TURN_REF_FIELD]


# ── no check for a reply nobody heard or one the model did not write (review finding 5) ──


class TestNotChecked:
    def test_a_spoken_reply_superseded_before_it_was_voiced(
        self, harness: Any, tmp_path: Path
    ) -> None:
        def barged(_messages: Any) -> ModelResponse:
            h.app._barge_in()  # the operator speaks again while the reply is being written
            return _says(CLAIM)

        h = _built(harness, tmp_path, barged)
        h.app.run_turn(TYPED)
        assert h.app.status()["turns"]["superseded"] == 1
        assert h.app._run_claims.waiting() == 0
        _drain(h)
        assert h.decider.claim_requests() == []

    @pytest.mark.parametrize("typed", [False, True])
    def test_a_failed_turns_fallback(
        self, harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: bool
    ) -> None:
        def exploding(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("the turn itself fell over")

        h = _built(harness, tmp_path)
        monkeypatch.setattr(app_module, "run_one_turn", exploding)
        if typed:
            h.app.controls().chat(TYPED)
        else:
            assert h.app.run_turn(TYPED).spoken == turn_module.FALLBACK_TEXT
        assert h.app._run_claims.waiting() == 0
        _drain(h)
        assert h.decider.claim_requests() == []
