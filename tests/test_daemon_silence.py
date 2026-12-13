"""Chosen silence in the daemon (embodiment issue 90; D5 c40, h28, obligation o8).

``stay_silent(reason)`` is offered on every turn the daemon runs: spoken, typed, and the
turn an agent starts on the mesh. A turn that calls it ends with no speech, no text
reply, no fallback sentence, no fixed confirmation after a tool round and no
degradation; it adds one to ``status()["turns"]["chosen_silence"]`` and publishes one
``silence`` event with the reason. The never-silent tests elsewhere
(``tests/test_daemon_app.py``'s tool-round guard, ``tests/test_turn.py``) run unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from embodiment import silence
from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import app as app_module
from embodiment.daemon import recall_events
from embodiment.daemon import text_turns as text_turns_module
from embodiment.turn import FALLBACK_TEXT
from tests import test_daemon_app as base
from tests import test_daemon_mesh as mesh_base
from tests import test_recall_events as recall_base
from tests import test_text_turns as text_base
from tests.test_daemon_app import FakeEndpoint
from tests.test_daemon_personas import _assistant_records
from tests.test_mesh_client import FakeIrcd, make_config

harness = base.harness
ircd = mesh_base.ircd

REASON = "they were talking to each other"
SPOKEN_TO_SOMEONE_ELSE = "דני, תביא את המפתחות מהרכב"
TYPED = "רק רושם לעצמי: לקנות חלב"
UNADDRESSED = "דני, המפתחות"
#: The reply event's kind, and the chat answer's field of the same name.
REPLY = "reply"


def _call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"call-{name}", name=name, arguments=arguments)


def _silent(*extra: ToolCall) -> ModelResponse:
    return ModelResponse(
        content="",
        tool_calls=[*extra, _call(silence.STAY_SILENT_TOOL_NAME, reason=REASON)],
        prompt_tokens=3,
        completion_tokens=4,
    )


class Script:
    """The model: the scripted steps, then a plain reply. Records prompts and tools."""

    def __init__(self, *steps: ModelResponse) -> None:
        self.steps = list(steps)
        self.tools: list[list[str]] = []
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        self.tools.append([t["function"]["name"] for t in tools or []])
        self.prompts.append(messages[0]["content"])
        if self.steps:
            return self.steps.pop(0)
        return ModelResponse(content=base.REPLY, prompt_tokens=3, completion_tokens=4)


def _voiced(harness: Any, script: Script, **overrides: Any) -> tuple[Any, list[str]]:
    sentences: list[str] = []
    h = harness(
        complete=script,
        synthesize=lambda sentence, config: sentences.append(sentence) or b"\x00\x00",
        **overrides,
    )
    h.app.attach_ear("host", FakeEndpoint())
    h.clear()
    return h, sentences


def _silence_events(h: Any) -> list[Any]:
    return h.events(silence.SILENCE_EVENT_KIND)


def _chosen(h: Any) -> int:
    """The chosen-silence counter in status."""
    return h.app.status()["turns"]["chosen_silence"]


def _codes(h: Any) -> list[str]:
    """The degradation codes this turn published (recall's own, e.g. no embedder here,
    are in every turn alike: a control turn tells them apart)."""
    return sorted(e.data["code"] for e in h.events("degradation"))


def _assistant_rows(h: Any) -> list[Any]:
    """Gwen's turns in the session logs: a chosen silence writes none."""
    return list(_assistant_records(h.state))


# ── spoken turns ──────────────────────────────────────────────────────────────


class TestASpokenTurnMayChooseSilence:
    def test_no_speech_no_reply_no_fallback_no_degradation(self, harness: Any) -> None:
        control, _ = _voiced(harness, Script())
        control.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)
        h, sentences = _voiced(harness, Script(_silent()))

        result = h.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)

        assert result.spoken == ""
        assert result.silence == REASON
        assert result.degradations == ()
        assert sentences == []
        assert h.events(REPLY) == []
        assert _assistant_rows(h) == []
        assert _assistant_rows(control)  # the control turn did write Gwen's reply
        assert _codes(h) == _codes(control)  # the silence added none of its own

    def test_a_superseded_turn_that_chose_silence_counts_once(self, harness: Any) -> None:
        script = Script(_silent())
        h, _ = _voiced(harness, script)
        inner = h.app._complete_turn

        def superseding(*args: Any, **kwargs: Any) -> Any:
            h.app._superseded_serial = h.app._turn_serial  # the room moved on mid-turn
            return inner(*args, **kwargs)

        h.app._complete_turn = superseding
        h.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)

        assert _chosen(h) == 1
        assert len(_silence_events(h)) == 1

    def test_it_counts_once_and_publishes_its_reason(self, harness: Any) -> None:
        h, _ = _voiced(harness, Script(_silent()))
        h.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)

        assert _chosen(h) == 1
        (event,) = _silence_events(h)
        assert event.data == {"reason": REASON, "path": "voice"}
        turns = h.app.status()["turns"]
        assert turns["completed"] == 1
        assert turns["failed"] == 0

    def test_the_tool_round_guard_does_not_confirm_after_a_silence(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """b4's guard speaks a fixed confirmation after a tool round that said nothing;
        after a chosen silence it must not (issue 90's own test)."""
        remember = _call(app_module.REMEMBER_TOOL_NAME, fact="the keys are in the car")
        h, sentences = _voiced(harness, Script(_silent(remember)))

        result = h.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)

        assert result.spoken == ""
        assert sentences == []
        assert app_module.REMEMBER_TOOL_NAME in result.tool_calls
        memory = h.app.status()["memory"]
        assert memory["remember_tool_calls"] == 1
        assert memory["tool_replies_answered"] == 0
        assert app_module.APP_TOOL_REPLY_UNSPOKEN not in h.ledger_codes()
        assert _chosen(h) == 1

    def test_the_tool_and_the_rule_are_offered(self, harness: Any) -> None:
        script = Script()
        h, _ = _voiced(harness, script)
        h.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)
        assert silence.STAY_SILENT_TOOL_NAME in script.tools[0]
        assert silence.PROMPT_LINE_HE in script.prompts[0]

    def test_a_turn_that_does_not_choose_silence_is_still_never_silent(self, harness: Any) -> None:
        h, sentences = _voiced(harness, Script(ModelResponse(content="")))
        result = h.app.run_turn(SPOKEN_TO_SOMEONE_ELSE)
        assert result.spoken == FALLBACK_TEXT
        assert sentences
        assert _chosen(h) == 0
        assert _silence_events(h) == []


# ── typed turns ───────────────────────────────────────────────────────────────


class TestATypedTurnMayChooseSilence:
    def test_no_reply_text_no_fallback_no_degradation(self, harness: Any) -> None:
        control = harness(complete=Script())
        control.clear()
        assert control.app.controls().chat(TYPED)[REPLY] == base.REPLY
        h = harness(complete=Script(_silent()))
        h.clear()

        answer = h.app.controls().chat(TYPED)

        assert answer["ok"] is True
        assert answer[REPLY] == ""
        assert answer["fallback"] is None
        assert h.events(REPLY) == []
        assert _assistant_rows(h) == []
        assert _assistant_rows(control)  # the control turn did write Gwen's reply
        assert text_turns_module.TEXT_TURN_FAILED not in h.ledger_codes()
        assert _codes(h) == _codes(control)  # the silence added none of its own

    def test_the_answer_says_so_and_a_normal_answer_does_not(self, harness: Any) -> None:
        chosen = harness(complete=Script(_silent()))
        chosen.clear()
        normal = harness(complete=Script())
        normal.clear()

        silent_answer = chosen.app.controls().chat(TYPED)
        normal_answer = normal.app.controls().chat(TYPED)

        assert silent_answer["silent"] is True
        assert silent_answer[REPLY] == ""
        assert normal_answer["silent"] is False

    def test_it_counts_and_publishes_with_the_typed_path(self, harness: Any) -> None:
        script = Script(_silent())
        h = harness(complete=script)
        h.clear()
        h.app.controls().chat(TYPED)
        assert _chosen(h) == 1
        (event,) = _silence_events(h)
        assert event.data == {"reason": REASON, "path": "typed"}

    def test_the_tool_and_the_rule_are_offered(self, harness: Any) -> None:
        script = Script()
        h = harness(complete=script)
        assert h.app.controls().chat(TYPED)[REPLY] == base.REPLY
        assert silence.STAY_SILENT_TOOL_NAME in script.tools[0]
        assert silence.PROMPT_LINE_HE in script.prompts[0]

    def test_an_english_persona_gets_the_english_rule(self, harness: Any) -> None:
        script = Script()
        h = harness(complete=script)
        h.app.personas.create(persona_id="ada", name="Ada", language="en")
        h.app.set_conversation_persona("ada")
        h.app.controls().chat("hello")
        assert silence.PROMPT_LINE_EN in script.prompts[0]
        assert silence.PROMPT_LINE_HE not in script.prompts[0]


# ── a turn another agent started on the mesh ──────────────────────────────────


class TestAnAgentStartedTurnMayChooseSilence:
    def test_nothing_is_sent_back_and_nothing_is_a_failure(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = mesh_base._wired(harness, mesh_base._lane(tmp_path, make_config(ircd)), _silent())
        h.app.start()
        mesh_base._registered(h)
        ircd.push(f":{mesh_base.AGENT}!a@127.0.0.1 PRIVMSG #general :{mesh_base.MENTION}")

        mesh_base.wait_for(lambda: _chosen(h) == 1)

        assert silence.STAY_SILENT_TOOL_NAME in h.script.tool_names()
        assert ircd.sent(f"PRIVMSG #general :{mesh_base.AGENT}: ") == []
        assert mesh_base._mesh_events(h, "gwen_replied") == []
        assert h.app.status()["mesh"]["reply_failures"] == 0
        assert app_module.APP_MESH_REPLY_FAILED not in h.ledger_codes()


# ── the seams a silent reply passes through ──────────────────────────────────


class TestTheReplySeamsTellChosenFromFailed:
    """``BackgroundRecall`` and ``TextTurns`` keep the never-silent rule for an empty
    completion and let a :class:`~embodiment.silence.SilentReply` through."""

    def test_background_recall_speaks_nothing_and_records_nothing(self) -> None:
        h = recall_base.Harness(first=silence.SilentReply())
        outcome = h.app.run_turn(UNADDRESSED)
        assert outcome.silent is True
        assert outcome.spoken == ()
        assert h.spoken == []
        assert h.records == []
        assert len(h.requests) == 1  # no second, memory-less attempt

    def test_background_recall_still_falls_back_on_an_empty_completion(self) -> None:
        h = recall_base.Harness(first="")
        outcome = h.app.run_turn(UNADDRESSED)
        assert outcome.silent is False
        assert h.spoken == [FALLBACK_TEXT]
        assert [code for code, _ in h.records] == [recall_events.RECALL_EVENTS_COMPLETE_FAILED]

    def test_a_late_memory_never_follows_up_a_chosen_silence(self) -> None:
        h = recall_base.Harness(first=silence.SilentReply())
        h.app.run_turn(UNADDRESSED)
        h.spawn.land()  # the recall lands after the (silent) reply
        assert h.spoken == []
        assert h.dropped_reasons() == {recall_events.DROP_CHOSE_SILENCE: 1}

    def test_text_turns_answer_ok_with_no_reply_and_write_nothing_as_hers(self) -> None:
        session = text_base.FakeSession()
        turns, recorded = text_base.make(
            run_text_turn=lambda text: silence.SilentReply(), session=session
        )
        result = turns.handle_text(TYPED)
        assert result.ok is True
        assert result.silent is True
        assert result.reply == ""
        assert recorded == []
        assert session.calls == [("user", TYPED)]

    def test_text_turns_still_fail_an_empty_reply(self) -> None:
        turns, recorded = text_base.make(
            run_text_turn=lambda text: "", session=text_base.FakeSession()
        )
        result = turns.handle_text(TYPED)
        assert result.ok is False
        assert result.silent is False
        assert [code for code, _ in recorded] == [text_turns_module.TEXT_TURN_FAILED]
