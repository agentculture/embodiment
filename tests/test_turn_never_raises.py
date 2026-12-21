"""Part of the turn tests (split from test_turn.py)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any, Callable

import pytest

from embodiment.contract import ModelResponse, ToolCall
from embodiment.loop import EXIT_BUDGET
from embodiment.safe_reason import UNSAFE_ENV
from embodiment.tools import ToolRegistry, bind_tools, tools_withheld
from embodiment.turn import (
    DEGRADED_BUDGET_EXHAUSTED,
    DEGRADED_FINAL_WITHOUT_TOOLS,
    DEGRADED_SEAM_ABORTED,
    FALLBACK_TEXT,
    SYSTEM_PROMPT,
    TurnConfig,
    TurnResult,
    turn,
)
from tests._turn_support import Scripted, _calls, _says
from tests.test_safe_reason import (
    MARKER,
    assert_no_speech,
    assert_speech_present,
    hostile_exception,
)

# ── never-raise ───────────────────────────────────────────────────────────────


class TestTheTurnNeverRaises:
    def test_a_seam_that_explodes_becomes_a_degradation_and_a_fallback(self) -> None:
        def dead(messages: list[dict[str, Any]]) -> ModelResponse:
            raise ConnectionError("gateway is down")

        result = turn("שלום", dead)
        codes = {d.code for d in result.degradations}
        assert DEGRADED_SEAM_ABORTED in codes
        assert result.spoken == FALLBACK_TEXT

        # This used to assert the seam's MESSAGE appeared in the reason. That
        # assertion encoded the leak: the message is the dependency's text and
        # an HTTP client puts the request body in it. The fault must still be
        # nameable, so the class names are asserted instead — which is what an
        # operator looks for — and the message is asserted ABSENT.
        reasons = " ".join(d.reason for d in result.degradations)
        assert "ConnectionError" in reasons
        assert "LoopAborted" in reasons
        assert "gateway is down" not in reasons

    def test_a_seam_that_dies_after_speaking_still_speaks_what_it_said(self) -> None:
        state = {"n": 0}

        def flaky(messages: list[dict[str, Any]]) -> ModelResponse:
            state["n"] += 1
            if state["n"] == 1:
                said = _calls("ping")
                said.content = "רגע, בודקת."
                return said
            raise ConnectionError("died mid-turn")

        seam: Callable[[list[dict[str, Any]]], ModelResponse] = flaky
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        result = turn("שלום", seam, tools=registry)
        assert DEGRADED_SEAM_ABORTED in {d.code for d in result.degradations}
        assert result.spoken == "רגע, בודקת."
        assert result.tool_calls == ("ping",)

    def test_an_aborted_turn_never_speaks_the_loops_diagnostic_summary(self) -> None:
        def dead(messages: list[dict[str, Any]]) -> ModelResponse:
            raise ConnectionError("gateway is down")

        result = turn("שלום", dead)
        assert "aborted after" not in result.spoken

    def test_a_result_is_always_a_frozen_turn_result_with_spoken_text(self) -> None:
        result = turn("שלום", Scripted(_says("כן.")))
        assert isinstance(result, TurnResult)
        with pytest.raises(FrozenInstanceError):
            result.spoken = "no"  # type: ignore[misc]
        assert set(result.to_dict()) == {
            "spoken",
            "degradations",
            "tool_calls",
            "steps",
            "exit_reason",
        }


# ── the invariants the criteria assume ────────────────────────────────────────


class TestTheVerbatimInvariant:
    def test_the_model_sees_the_callers_words_exactly(self) -> None:
        text = "  שלום,\n\tמה השעה?  "
        seam = Scripted(_says("עכשיו שלוש."))
        turn(text, seam)
        user = [m for m in seam.calls[0] if m["role"] == "user"]
        assert len(user) == 1
        assert user[0]["content"] == text

    def test_the_packet_carries_the_original_verbatim(self) -> None:
        text = "שלום\n\nמה נשמע?   "
        result = turn(text, Scripted(_says("טוב.")))
        assert result.packet is not None
        assert result.packet.original == text

    def test_no_perception_seam_is_dialled(self) -> None:
        """Intake costs zero model calls: the seam sees exactly the loop's turns."""
        seam = Scripted(_says("כן."))
        turn("שלום", seam)
        assert seam.count == 1


class TestIdentityFraming:
    def test_an_unconfigured_identity_leaves_the_prompt_byte_identical(self) -> None:
        seam = Scripted(_says("כן."))
        turn("שלום", seam)
        system = [m for m in seam.calls[0] if m["role"] == "system"][0]
        assert system["content"] == SYSTEM_PROMPT

    def test_a_custom_base_prompt_also_survives_unframed(self) -> None:
        seam = Scripted(_says("כן."))
        turn("שלום", seam, config=TurnConfig(system_prompt="BASE"))
        assert [m for m in seam.calls[0] if m["role"] == "system"][0]["content"] == "BASE"

    def test_a_configured_identity_frames_the_prompt_without_losing_the_base(self) -> None:
        seam = Scripted(_says("כן."))
        turn("שלום", seam, config=TurnConfig(identity="Gwen"))
        system = [m for m in seam.calls[0] if m["role"] == "system"][0]["content"]
        assert system != SYSTEM_PROMPT
        assert SYSTEM_PROMPT in system
        assert "Gwen" in system


class TestConfigDefaults:
    def test_the_role_defaults_to_senses(self) -> None:
        assert TurnConfig().role == "senses"

    def test_max_tokens_is_generous_because_truncation_is_silence(self) -> None:
        assert TurnConfig().max_tokens == 16000

    def test_the_system_prompt_is_hebrew(self) -> None:
        assert any("֐" <= ch <= "ת" for ch in TurnConfig().system_prompt)

    def test_the_fallback_is_never_empty(self) -> None:
        assert TurnConfig().fallback_text.strip()

    def test_the_budget_leaves_room_for_a_tool_and_a_reply(self) -> None:
        assert TurnConfig().max_steps >= 2


class TestNoSpeechReachesATurnRecord:
    """Wave-1 lesson 5, proved by planting a marker and scanning everything.

    The leak this closes was measured, not imagined: a seam that raises
    ``RuntimeError(f"400 bad request: body={messages}")`` — which is what an
    HTTP client does — put the entire system prompt and the user's turn into
    ``turn-seam-aborted``'s reason, and from there into the operational log and
    the dashboard event stream.
    """

    @staticmethod
    def _seam_echoing_the_request(marker: str):
        def seam(messages, tools=None):
            raise RuntimeError(f"{marker} 400 bad request: body={messages}")

        return seam

    @staticmethod
    def _recorded(result: TurnResult) -> tuple[Any, ...]:
        """The surfaces that become RECORDS, which is what lesson 5 is about.

        Deliberately NOT the whole :class:`TurnResult`: its ``packet`` carries
        ``original``, the user's words verbatim, and that is the arc's core
        invariant rather than a leak — the daemon needs them to answer. What
        must never carry speech is what gets *recorded*: the degradations, and
        the ``to_dict()`` a host logs or puts on an event stream.
        """
        return (result.to_dict(), result.degradations, result.spoken)

    def test_a_seam_that_echoes_the_request_leaks_nothing(self) -> None:
        result = turn(MARKER, self._seam_echoing_the_request(MARKER))
        assert_no_speech(MARKER, *self._recorded(result))

    def test_the_serialised_turn_omits_the_verbatim_packet(self) -> None:
        """The existing design that makes the above true; pinned so it stays.

        ``to_dict`` is the log/event shape and it leaves ``packet`` out. If a
        future edit added it for convenience, every promise here would quietly
        become false, so the omission is asserted rather than assumed.
        """
        result = turn(MARKER, lambda messages, tools=None: _says("ok"))
        assert "packet" not in result.to_dict()
        assert result.packet is not None
        assert MARKER in (result.packet.original or "")

    def test_the_seam_abort_is_still_named(self) -> None:
        result = turn(MARKER, self._seam_echoing_the_request(MARKER))
        codes = [d.code for d in result.degradations]
        assert "turn-seam-aborted" in codes
        reason = next(d.reason for d in result.degradations if d.code == "turn-seam-aborted")
        assert "RuntimeError" in reason, reason

    def test_a_hostile_exception_leaks_through_no_corner(self) -> None:
        """args, __cause__ and __notes__ as well as the message."""

        def seam(messages, tools=None):
            raise hostile_exception(MARKER)

        result = turn(MARKER, seam)
        assert_no_speech(MARKER, *self._recorded(result))

    def test_the_marker_appears_when_the_unsafe_hatch_is_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The negative control: this suite's scanning really does reach here."""
        monkeypatch.setenv(UNSAFE_ENV, "1")
        result = turn(MARKER, self._seam_echoing_the_request(MARKER))
        assert_speech_present(MARKER, result.degradations)


# ── the final step goes out without tools (t12/c8: Nemotron Bolt looped live) ──


class TestTheFinalStepHasNoTools:
    """A model that would call tools forever must answer on the turn's last step."""

    @staticmethod
    def _registry() -> ToolRegistry:
        registry = ToolRegistry()
        registry.register("clock", {"type": "object"}, lambda: "12:00")
        return registry

    @staticmethod
    def _obedient(seen: list[dict[str, Any]]) -> Any:
        """Calls a tool whenever it is offered one; answers when it is not."""

        def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
            seen.append({"tools": tools, "last": messages[-1]})
            if tools:
                n = len(seen)
                return ModelResponse(
                    content="",
                    tool_calls=[ToolCall(id=f"c{n}", name="clock", arguments={})],
                    completion_tokens=3,
                )
            return ModelResponse(content="השעה 12.", completion_tokens=3)

        return seam

    def test_a_looping_model_answers_on_the_last_step(self) -> None:
        registry, seen = self._registry(), []
        result = turn(
            "מה השעה?",
            bind_tools(self._obedient(seen), registry),
            tools=registry,
            config=TurnConfig(max_steps=4),
        )
        assert result.spoken == "השעה 12."
        assert result.exit_reason != EXIT_BUDGET
        assert len(seen) == 4  # the budget is unchanged: no extra call
        assert [bool(call["tools"]) for call in seen] == [True, True, True, False]
        # nothing is appended: the last call sees the transcript, the tool results last
        assert seen[-1]["last"]["role"] == "tool"
        assert result.tool_calls == ("clock",) * 3

    def test_the_withheld_step_is_recorded(self) -> None:
        registry = self._registry()
        result = turn(
            "מה השעה?",
            bind_tools(self._obedient([]), registry),
            tools=registry,
            config=TurnConfig(max_steps=3),
        )
        (record,) = [d for d in result.degradations if d.code == DEGRADED_FINAL_WITHOUT_TOOLS]
        assert "step 3" in record.reason
        assert DEGRADED_BUDGET_EXHAUSTED not in {d.code for d in result.degradations}

    def test_a_turn_that_answers_early_is_untouched(self) -> None:
        registry, seen = self._registry(), []

        def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
            seen.append(tools)
            if len(seen) == 1:
                return ModelResponse(
                    content="",
                    tool_calls=[ToolCall(id="c1", name="clock", arguments={})],
                    completion_tokens=3,
                )
            return ModelResponse(content="השעה 12.", completion_tokens=3)

        result = turn("מה השעה?", bind_tools(seam, registry), tools=registry, config=TurnConfig())
        assert result.spoken == "השעה 12."
        assert len(seen) == 2
        assert all(seen)
        assert result.degradations == ()

    def test_no_tools_or_one_step_withholds_nothing(self) -> None:
        seen: list[Any] = []
        one = self._registry()
        turn(
            "מה השעה?",
            bind_tools(self._obedient(seen), one),
            tools=one,
            config=TurnConfig(max_steps=1),
        )
        assert seen[0]["tools"]  # the only step keeps its tools
        result = turn("שלום", Scripted(_says("שלום לך")), config=TurnConfig(max_steps=2))
        assert result.degradations == ()

    def test_a_hosts_wrapper_still_runs_on_the_withheld_step(self) -> None:
        registry, seen, wrapped = self._registry(), [], []
        bound = bind_tools(self._obedient(seen), registry)

        def timed(messages: list[dict[str, Any]]) -> ModelResponse:
            wrapped.append(len(messages))
            return bound(messages)

        setattr(timed, "__embodiment_bound_registry__", registry)
        result = turn("מה השעה?", timed, tools=registry, config=TurnConfig(max_steps=3))
        assert result.spoken == "השעה 12."
        assert len(wrapped) == 3
        assert seen[-1]["tools"] is None


def test_tools_withheld_is_scoped_to_its_block() -> None:
    registry, seen = ToolRegistry(), []
    registry.register("clock", {"type": "object"}, lambda: "12:00")

    def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
        seen.append(tools)
        return ModelResponse(content="ok")

    bound = bind_tools(seam, registry)
    bound([])
    with tools_withheld():
        bound([])
        with tools_withheld():
            bound([])
        bound([])
    bound([])
    assert [t is None for t in seen] == [False, True, True, True, False]
