"""Chosen silence in the turn engine (embodiment issue 90; D5 c40, h28, obligation o8).

A turn that calls ``stay_silent(reason)`` ends with no words, no fallback sentence and
no degradation, and says why. Every other empty ending keeps the never-silent rule:
``tests/test_turn.py``'s ``TestCriterion3NeverSilence`` pins that, unchanged, and the
cases here that do NOT call the tool pin it again with the tool registered.
"""

from __future__ import annotations

from typing import Any

from embodiment import silence
from embodiment.contract import ModelResponse, ToolCall
from embodiment.loop import EXIT_FINISHED
from embodiment.tools import ToolRegistry, bind_tools
from embodiment.turn import (
    DEGRADED_EMPTY_COMPLETION,
    DEGRADED_UNSPEAKABLE_COMPLETION,
    FALLBACK_TEXT,
    TurnResult,
    turn,
)

REASON = "they are talking to each other, not to me"
REASON_FIELD = "reason"
SPOKEN = "שלום לך."


class Scripted:
    """A schema-aware seam: one scripted response per call; records the tools offered."""

    def __init__(self, *responses: ModelResponse, usage: int = 4) -> None:
        self.responses = list(responses)
        self.tools: list[Any] = []
        self.usage = usage

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        self.tools.append(tools)
        response = self.responses.pop(0)
        if self.usage:
            response.completion_tokens = self.usage
        return response


def _silent_call(reason: object = REASON, content: str = "") -> ModelResponse:
    arguments = {} if reason is None else {REASON_FIELD: reason}
    return ModelResponse(
        content=content,
        tool_calls=[ToolCall(id="s1", name=silence.STAY_SILENT_TOOL_NAME, arguments=arguments)],
    )


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    silence.register_stay_silent(registry)
    return registry


def _run(*responses: ModelResponse, usage: int = 4) -> tuple[TurnResult, Scripted]:
    registry = _registry()
    seam = Scripted(*responses, usage=usage)
    return turn("שלום", bind_tools(seam, registry), tools=registry), seam


# ── the tool ──────────────────────────────────────────────────────────────────


class TestTheTool:
    def test_it_is_registered_as_a_finishing_tool_with_a_required_reason(self) -> None:
        registry = _registry()
        spec = registry.specs[silence.STAY_SILENT_TOOL_NAME]
        assert spec.finishes is True
        assert spec.parameters["required"] == [REASON_FIELD]
        assert REASON_FIELD in spec.parameters["properties"]

    def test_registering_twice_keeps_one(self) -> None:
        registry = _registry()
        assert silence.register_stay_silent(registry) is None
        assert registry.names() == (silence.STAY_SILENT_TOOL_NAME,)

    def test_it_reaches_the_wire(self) -> None:
        _, seam = _run(_silent_call())
        names = [entry["function"]["name"] for entry in seam.tools[0]]
        assert silence.STAY_SILENT_TOOL_NAME in names

    def test_the_tool_never_raises_whatever_the_model_sent(self) -> None:
        assert silence.stay_silent() == silence.SILENCE_ACKNOWLEDGED
        assert silence.stay_silent(reason=7, extra=[1]) == silence.SILENCE_ACKNOWLEDGED

    def test_the_prompt_rule_names_the_tool_in_both_languages(self) -> None:
        assert silence.STAY_SILENT_TOOL_NAME in silence.prompt_line("he")
        assert silence.STAY_SILENT_TOOL_NAME in silence.prompt_line("en")
        assert silence.prompt_line("he") == silence.PROMPT_LINE_HE
        assert silence.prompt_line("fr") == silence.PROMPT_LINE_EN

    def test_a_silent_reply_is_an_empty_str_of_its_own_type(self) -> None:
        reply = silence.SilentReply()
        assert reply == ""
        assert isinstance(reply, str)
        assert isinstance(reply, silence.SilentReply)
        assert not isinstance("", silence.SilentReply)

    def test_the_event_caps_the_reason(self) -> None:
        data = silence.silence_event("x" * 1000, "voice")
        assert len(data[REASON_FIELD]) == silence.MAX_REASON_CHARS
        assert data["path"] == "voice"

    def test_the_counter_counts(self) -> None:
        counter = silence.SilenceCount()
        assert counter.count == 0
        assert counter.note() == 1
        assert counter.count == 1


# ── o8: a turn that calls stay_silent ─────────────────────────────────────────


class TestAChosenSilence:
    def test_ends_with_no_words_no_fallback_and_no_degradation(self) -> None:
        result, seam = _run(_silent_call())
        assert result.spoken == ""
        assert result.spoken != FALLBACK_TEXT
        assert result.silence == REASON
        assert result.degradations == ()
        assert result.exit_reason == EXIT_FINISHED
        assert len(seam.tools) == 1  # the turn ended on the call: no further step

    def test_the_reason_is_in_the_result_dict(self) -> None:
        result, _ = _run(_silent_call())
        assert result.to_dict()["silence"] == REASON

    def test_prose_beside_the_call_is_not_spoken(self) -> None:
        result, _ = _run(_silent_call(content=SPOKEN))
        assert result.spoken == ""
        assert result.silence == REASON

    def test_a_seam_reporting_no_usage_adds_no_degradation(self) -> None:
        """Nothing is spoken, so there is nothing whose truncation went unchecked."""
        result, _ = _run(_silent_call(), usage=0)
        assert result.spoken == ""
        assert result.degradations == ()

    def test_a_missing_or_non_text_reason_is_still_a_silence(self) -> None:
        missing, _ = _run(_silent_call(reason=None))
        assert missing.silence == ""
        assert missing.spoken == ""
        odd, _ = _run(_silent_call(reason=["x"]))
        assert odd.silence == ""
        assert odd.degradations == ()

    def test_a_long_reason_is_capped(self) -> None:
        result, _ = _run(_silent_call(reason="y" * 1000))
        assert result.silence == "y" * silence.MAX_REASON_CHARS


# ── the never-silent rule for every other ending ─────────────────────────────


class TestEveryOtherEndingIsStillNeverSilent:
    def test_a_turn_that_does_not_call_it_answers_in_its_own_words(self) -> None:
        result, _ = _run(ModelResponse(content=SPOKEN))
        assert result.spoken == SPOKEN
        assert result.silence is None

    def test_an_empty_completion_still_falls_back_and_degrades(self) -> None:
        result, _ = _run(ModelResponse(content=""))
        assert result.spoken == FALLBACK_TEXT
        assert result.silence is None
        assert DEGRADED_EMPTY_COMPLETION in [d.code for d in result.degradations]

    def test_an_unspeakable_completion_still_falls_back_and_degrades(self) -> None:
        result, _ = _run(ModelResponse(content="..."))
        assert result.spoken == FALLBACK_TEXT
        assert DEGRADED_UNSPEAKABLE_COMPLETION in [d.code for d in result.degradations]

    def test_a_call_to_an_unregistered_stay_silent_is_not_a_silence(self) -> None:
        """Without the tool registered the call fails as unknown: the model self-corrects
        and the turn speaks, exactly as for any other unknown tool."""
        registry = ToolRegistry()
        registry.register("noop", {"type": "object"}, lambda: "ok")
        seam = Scripted(_silent_call(), ModelResponse(content=SPOKEN))
        result = turn("שלום", bind_tools(seam, registry), tools=registry)
        assert result.spoken == SPOKEN
        assert result.silence is None

    def test_no_outcome_is_no_silence(self) -> None:
        assert silence.chosen_silence(None) is None
