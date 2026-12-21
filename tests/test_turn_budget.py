"""Part of the turn tests (split from test_turn.py)."""

from __future__ import annotations

from typing import Any

import pytest

from embodiment.contract import ModelResponse, ToolCall
from embodiment.loop import EXIT_BUDGET
from embodiment.tools import ToolRegistry, bind_tools
from embodiment.turn import (
    DEGRADED_BUDGET_EXHAUSTED,
    DEGRADED_EMPTY_COMPLETION,
    DEGRADED_FALLBACK_BLANK,
    DEGRADED_FINAL_WITHOUT_TOOLS,
    DEGRADED_TRUNCATION_SUSPECTED,
    DEGRADED_UNSPEAKABLE_COMPLETION,
    FALLBACK_TEXT,
    TurnConfig,
    TurnResult,
    is_speakable,
    turn,
)
from tests._turn_support import EVERY_REACHABLE_EXIT, EXITS_WITH_NONBLANK_CONTENT, Scripted, _says

# ── fix 3: a budget exit is not an empty completion ───────────────────────────


class TestBudgetExhaustionHasItsOwnCode:
    """Nothing was empty — the budget ran out mid-tool-use. Say the right thing."""

    @staticmethod
    def _tool_looping_turn(max_steps: int = 8) -> TurnResult:
        registry = ToolRegistry()
        registry.register("clock", {"type": "object"}, lambda: "12:00")
        calls = {"n": 0}

        def always_calls_a_tool(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
            calls["n"] += 1
            return ModelResponse(
                content="",
                tool_calls=[ToolCall(id=f"c{calls['n']}", name="clock", arguments={})],
                completion_tokens=3,
            )

        seam = bind_tools(always_calls_a_tool, registry)
        return turn(
            "מה השעה?",
            seam,
            tools=registry,
            config=TurnConfig(max_steps=max_steps),
        )

    def test_a_budget_exit_records_budget_exhausted_not_empty_completion(self) -> None:
        result = self._tool_looping_turn()
        codes = {d.code for d in result.degradations}
        assert DEGRADED_BUDGET_EXHAUSTED in codes
        assert DEGRADED_EMPTY_COMPLETION not in codes

    def test_the_reason_carries_the_steps_and_the_tool_calls(self) -> None:
        result = self._tool_looping_turn()
        reason = next(d.reason for d in result.degradations if d.code == DEGRADED_BUDGET_EXHAUSTED)
        assert "8" in reason
        assert "tool call" in reason

    def test_a_budget_exit_still_speaks_the_fallback(self) -> None:
        result = self._tool_looping_turn()
        assert result.exit_reason == EXIT_BUDGET
        assert result.spoken == FALLBACK_TEXT
        assert result.tool_calls == ("clock",) * 8

    def test_a_budget_exit_that_did_produce_prose_records_nothing_about_it(self) -> None:
        """The model answered on the way; the budget running out is not a fault."""
        registry = ToolRegistry()
        registry.register("clock", {}, lambda: "12:00")
        calls = {"n": 0}

        def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
            calls["n"] += 1
            return ModelResponse(
                content="השעה 12.",
                tool_calls=[ToolCall(id=f"c{calls['n']}", name="clock", arguments={})],
                completion_tokens=3,
            )

        result = turn(
            "מה השעה?",
            bind_tools(seam, registry),
            tools=registry,
            config=TurnConfig(max_steps=3),
        )
        assert result.exit_reason == EXIT_BUDGET
        assert result.spoken == "השעה 12."
        # nothing about the budget; only that the last step went out without tools
        assert [d.code for d in result.degradations] == [DEGRADED_FINAL_WITHOUT_TOOLS]

    def test_a_genuinely_empty_completion_keeps_the_empty_code(self) -> None:
        result = turn("שלום", Scripted(_says("")))
        assert [d.code for d in result.degradations] == [DEGRADED_EMPTY_COMPLETION]


# ── fix 4: a blank configured fallback must not become silence ────────────────


class TestABlankFallbackNeverBecomesSilence:
    """``cfg.fallback_text or FALLBACK_TEXT`` let a whitespace string through.

    A whitespace string is truthy, so a host that configured ``"   "`` got a
    turn that spoke three spaces — silence, which is the one thing this module
    promises never to produce.
    """

    @pytest.mark.parametrize("blank", ["   ", "\n", "\t\t", "", " \n "])
    def test_a_blank_configured_fallback_speaks_the_builtin_one(self, blank: str) -> None:
        result = turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text=blank))
        assert result.spoken == FALLBACK_TEXT
        assert result.spoken.strip()

    @pytest.mark.parametrize("blank", ["   ", "\n", ""])
    def test_a_blank_configured_fallback_is_recorded_once(self, blank: str) -> None:
        result = turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text=blank))
        codes = [d.code for d in result.degradations]
        assert codes.count(DEGRADED_FALLBACK_BLANK) == 1
        assert DEGRADED_EMPTY_COMPLETION in codes

    def test_the_reason_says_the_configured_fallback_was_blank(self) -> None:
        result = turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text="  "))
        reason = next(d.reason for d in result.degradations if d.code == DEGRADED_FALLBACK_BLANK)
        assert "fallback_text" in reason
        assert "no letter or number" in reason

    def test_a_usable_configured_fallback_records_nothing_about_being_blank(self) -> None:
        cfg = TurnConfig(fallback_text="אין לי מה לומר.")
        result = turn("שלום", Scripted(_says("")), config=cfg)
        assert DEGRADED_FALLBACK_BLANK not in {d.code for d in result.degradations}
        assert result.spoken == "אין לי מה לומר."

    def test_a_whitespace_only_completion_is_not_spoken_as_words(self) -> None:
        result = turn("שלום", Scripted(_says("   \n  ")))
        assert result.spoken == FALLBACK_TEXT
        assert DEGRADED_EMPTY_COMPLETION in {d.code for d in result.degradations}

    def test_a_whitespace_only_completion_with_a_blank_fallback_still_speaks(self) -> None:
        result = turn("שלום", Scripted(_says("  ")), config=TurnConfig(fallback_text="\t"))
        assert result.spoken == FALLBACK_TEXT

    def test_a_truncated_whitespace_only_completion_still_speaks(self) -> None:
        result = turn(
            "שלום",
            Scripted(_says("   ", completion_tokens=32)),
            config=TurnConfig(max_tokens=32, fallback_text=" "),
        )
        assert result.spoken == FALLBACK_TEXT
        assert DEGRADED_TRUNCATION_SUSPECTED in {d.code for d in result.degradations}


# ── fix 5: invisible is not speakable ─────────────────────────────────────────


class TestIsSpeakable:
    """The one predicate the gate and its guard test both use.

    ``.strip()`` removes whitespace and nothing else, so a zero-width space, a
    BOM or a string of dots survived it and reached a TTS engine that then said
    nothing. Speakable means *at least one letter or number*.
    """

    @pytest.mark.parametrize(
        "text",
        ["שלום", "hello", "42", "  כן  ", "a…", "1.", "gwen​ה", "ok!"],
    )
    def test_text_with_a_letter_or_number_is_speakable(self, text: str) -> None:
        assert is_speakable(text)

    @pytest.mark.parametrize(
        "text",
        ["", "   ", "\n\t", " ", "​", " ​", "﻿", "...", "?!", "—", "··"],
    )
    def test_text_with_nothing_to_say_is_not_speakable(self, text: str) -> None:
        assert not is_speakable(text)

    def test_a_non_string_is_not_speakable_rather_than_raising(self) -> None:
        assert not is_speakable(None)  # type: ignore[arg-type]


class TestInvisibleOutputIsNotSpokenSilently:
    """The measured defect: an invisible-only completion, recorded and replaced."""

    def test_an_invisible_only_completion_speaks_the_fallback(self) -> None:
        cfg = TurnConfig(fallback_text="בסדר.")
        result = turn("שלום", Scripted(_says(" ​")), config=cfg)
        assert result.spoken == "בסדר."
        assert DEGRADED_UNSPEAKABLE_COMPLETION in {d.code for d in result.degradations}

    def test_a_punctuation_only_completion_is_not_speech(self) -> None:
        result = turn("שלום", Scripted(_says("...")))
        assert result.spoken == FALLBACK_TEXT
        assert DEGRADED_UNSPEAKABLE_COMPLETION in {d.code for d in result.degradations}

    def test_a_bom_only_completion_is_not_speech(self) -> None:
        result = turn("שלום", Scripted(_says("﻿")))
        assert result.spoken == FALLBACK_TEXT
        assert DEGRADED_UNSPEAKABLE_COMPLETION in {d.code for d in result.degradations}

    def test_a_punctuation_only_fallback_is_as_silent_as_a_blank_one(self) -> None:
        result = turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text="..."))
        assert result.spoken == FALLBACK_TEXT
        assert DEGRADED_FALLBACK_BLANK in {d.code for d in result.degradations}

    def test_an_invisible_only_completion_with_an_unspeakable_fallback_still_speaks(self) -> None:
        result = turn("שלום", Scripted(_says("​")), config=TurnConfig(fallback_text="!!"))
        assert result.spoken == FALLBACK_TEXT
        codes = {d.code for d in result.degradations}
        assert {DEGRADED_UNSPEAKABLE_COMPLETION, DEGRADED_FALLBACK_BLANK} <= codes


# ── fix 6: a reply that cannot be voiced is not an absent reply ───────────────


class TestAnUnspeakableReplyIsNotAnEmptyOne:
    """The model DID answer. Replacing it is right; calling it empty is not.

    A host debugging "why does Gwen keep apologising" reads the ledger. Told
    ``turn-empty-completion`` it goes hunting an empty-output bug that does not
    exist; told ``turn-unspeakable-completion`` with a category summary it can
    see at a glance whether the model is emitting punctuation, an emoji or a
    stray format character, and go and fix the prompt.
    """

    @pytest.mark.parametrize("content", ["?", "...", "!!", "🙂", "​", "﻿", "—"])
    def test_a_present_but_unvoiceable_reply_gets_its_own_code(self, content: str) -> None:
        result = turn("שלום", Scripted(_says(content)))
        codes = {d.code for d in result.degradations}
        assert DEGRADED_UNSPEAKABLE_COMPLETION in codes
        assert DEGRADED_EMPTY_COMPLETION not in codes
        assert result.spoken == FALLBACK_TEXT

    @pytest.mark.parametrize("content", ["", "   ", "\n\t", " "])
    def test_a_genuinely_absent_reply_keeps_the_empty_code(self, content: str) -> None:
        """Whitespace, NBSP included, strips to nothing: there was no reply."""
        result = turn("שלום", Scripted(_says(content)))
        codes = {d.code for d in result.degradations}
        assert DEGRADED_EMPTY_COMPLETION in codes
        assert DEGRADED_UNSPEAKABLE_COMPLETION not in codes

    def test_the_reason_counts_the_characters_and_names_no_letter_or_number(self) -> None:
        reason = self._reason("...")
        assert "3 character(s)" in reason
        assert "none" in reason
        assert "letter or number" in reason

    def test_the_reason_summarizes_punctuation_by_category(self) -> None:
        assert "Po x3" in self._reason("...")

    def test_the_reason_summarizes_an_emoji_by_category(self) -> None:
        assert "So x1" in self._reason("🙂")

    def test_the_reason_summarizes_a_format_character_by_category(self) -> None:
        assert "Cf x1" in self._reason("﻿")

    def test_the_reason_summarizes_a_mixed_reply(self) -> None:
        reason = self._reason("?!🙂")
        assert "Po x2" in reason
        assert "So x1" in reason

    def test_the_reason_never_carries_the_model_output_itself(self) -> None:
        """A degradation ledger is not a transcript."""
        assert "🙂" not in self._reason("🙂")
        assert "..." not in self._reason("...")

    def test_a_budget_exit_still_wins_over_the_unspeakable_code(self) -> None:
        registry = ToolRegistry()
        registry.register("clock", {}, lambda: "12:00")
        calls = {"n": 0}

        def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
            calls["n"] += 1
            return ModelResponse(
                content="...",
                tool_calls=[ToolCall(id=f"c{calls['n']}", name="clock", arguments={})],
                completion_tokens=3,
            )

        result = turn(
            "שלום",
            bind_tools(seam, registry),
            tools=registry,
            config=TurnConfig(max_steps=3),
        )
        codes = {d.code for d in result.degradations}
        assert DEGRADED_BUDGET_EXHAUSTED in codes
        assert DEGRADED_UNSPEAKABLE_COMPLETION not in codes
        assert DEGRADED_EMPTY_COMPLETION not in codes

    @staticmethod
    def _reason(content: str) -> str:
        result = turn("שלום", Scripted(_says(content)))
        return next(
            d.reason for d in result.degradations if d.code == DEGRADED_UNSPEAKABLE_COMPLETION
        )

    def test_speakable_text_carrying_an_invisible_is_spoken_unchanged(self) -> None:
        """A ZWSP among real words is the model's output, not a defect to repair."""
        said = "שלום​ לך."
        result = turn("שלום", Scripted(_says(said)))
        assert result.spoken == said
        assert result.degradations == ()

    def test_a_budget_exit_with_invisible_output_keeps_the_budget_code(self) -> None:
        registry = ToolRegistry()
        registry.register("clock", {}, lambda: "12:00")
        calls = {"n": 0}

        def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
            calls["n"] += 1
            return ModelResponse(
                content="​",
                tool_calls=[ToolCall(id=f"c{calls['n']}", name="clock", arguments={})],
                completion_tokens=3,
            )

        result = turn(
            "שלום",
            bind_tools(seam, registry),
            tools=registry,
            config=TurnConfig(max_steps=3),
        )
        codes = {d.code for d in result.degradations}
        assert DEGRADED_BUDGET_EXHAUSTED in codes
        assert DEGRADED_EMPTY_COMPLETION not in codes


class TestSpokenIsNeverBlankOnAnyReachableExit:
    """The module's one headline promise, swept across every exit it has.

    Named for what it guards rather than for a mechanism, because the mechanism
    is allowed to change and the promise is not: whatever happened, there are
    words to say. A new exit belongs in :data:`EVERY_REACHABLE_EXIT`.
    """

    @pytest.mark.parametrize("name", sorted(EVERY_REACHABLE_EXIT))
    def test_this_exit_still_speaks(self, name: str) -> None:
        """Asserted with the gate's OWN predicate, so the two cannot drift."""
        result = EVERY_REACHABLE_EXIT[name]()
        assert is_speakable(result.spoken), f"{name} produced silence: {result.spoken!r}"

    @pytest.mark.parametrize("name", sorted(EVERY_REACHABLE_EXIT))
    def test_this_exit_never_raised(self, name: str) -> None:
        assert isinstance(EVERY_REACHABLE_EXIT[name](), TurnResult)

    def test_every_degrading_exit_recorded_something(self) -> None:
        """Never-silence is worth nothing if the silence goes unexplained."""
        for name, build in sorted(EVERY_REACHABLE_EXIT.items()):
            if name == "clean":
                continue
            assert build().degradations, f"{name} degraded without a record"

    @pytest.mark.parametrize("name", sorted(EXITS_WITH_NONBLANK_CONTENT))
    def test_an_exit_whose_model_answered_is_never_called_empty(self, name: str) -> None:
        """A reply that cannot be voiced is still a reply. Never `empty`."""
        codes = {d.code for d in EVERY_REACHABLE_EXIT[name]().degradations}
        assert DEGRADED_EMPTY_COMPLETION not in codes, name

    def test_the_nonblank_list_names_only_real_exits(self) -> None:
        assert EXITS_WITH_NONBLANK_CONTENT <= set(EVERY_REACHABLE_EXIT)
