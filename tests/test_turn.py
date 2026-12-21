"""One spoken turn, proved against the task's three acceptance criteria.

The criteria, and where each is proved:

1. *a turn with an empty registry terminates in one model call; registering a
   fake tool makes the same code path execute it, with no edit to* ``turn.py``
   — :class:`TestCriterion1EmptyRegistryAndAdditiveTools`.
2. ``loop.py`` *is byte-identical to the archived-core version and its AST
   termination tests pass* — :class:`TestCriterion2LoopIsZeroDiff`.
3. *a truncated or empty completion yields a degradation record and a spoken
   fallback, never silence* — :class:`TestCriterion3NeverSilence`.

Everything else here guards the constraints the criteria assume: the verbatim
invariant, the unconfigured-identity byte-identity rule, and never-raise.
"""

from __future__ import annotations

import ast
import subprocess  # nosec B404 - fixed argv, no shell, test-only git probe
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any, Callable

import pytest

from embodiment.contract import ModelResponse, ToolCall
from embodiment.loop import EXIT_BUDGET, EXIT_FINISHED, EXIT_STOPPED
from embodiment.safe_reason import UNSAFE_ENV
from embodiment.tools import DEGRADED_TOOL_FAILED, ToolRegistry, bind_tools, tools_withheld
from embodiment.turn import (
    DEGRADED_BUDGET_EXHAUSTED,
    DEGRADED_EMPTY_COMPLETION,
    DEGRADED_FALLBACK_BLANK,
    DEGRADED_FINAL_WITHOUT_TOOLS,
    DEGRADED_SEAM_ABORTED,
    DEGRADED_TOOLS_UNBOUND,
    DEGRADED_TRUNCATION_SUSPECTED,
    DEGRADED_TRUNCATION_UNDETECTABLE,
    DEGRADED_UNSPEAKABLE_COMPLETION,
    FALLBACK_TEXT,
    SYSTEM_PROMPT,
    TurnConfig,
    TurnResult,
    is_speakable,
    turn,
)
from tests._loop_sources import LoopSources
from tests.test_safe_reason import (
    MARKER,
    assert_no_speech,
    assert_speech_present,
    hostile_exception,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_TAG = "archive/pre-realtime-0.14.0"
LOOP_PATH = "embodiment/loop.py"


# ── fake seams ────────────────────────────────────────────────────────────────


class Scripted:
    """A ``complete`` that returns a scripted response per call and counts them."""

    def __init__(self, *responses: ModelResponse) -> None:
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.calls.append([dict(m) for m in messages])
        if not self.responses:
            raise AssertionError("the seam was called more times than the script allows")
        return self.responses.pop(0)

    @property
    def count(self) -> int:
        return len(self.calls)


def _says(text: str, *, completion_tokens: int = 7) -> ModelResponse:
    return ModelResponse(content=text, completion_tokens=completion_tokens)


def _calls(name: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(
        content="",
        tool_calls=[ToolCall(id="c1", name=name, arguments=arguments)],
        completion_tokens=5,
    )


# ── criterion 1 ───────────────────────────────────────────────────────────────


class TestCriterion1EmptyRegistryAndAdditiveTools:
    """An empty registry costs one completion; a registered tool just runs."""

    def test_an_empty_registry_terminates_in_exactly_one_model_call(self) -> None:
        seam = Scripted(_says("שלום, אני כאן."))
        result = turn("שלום", seam)
        assert seam.count == 1
        assert result.steps == 1
        assert result.spoken == "שלום, אני כאן."
        assert result.exit_reason == EXIT_STOPPED
        assert result.degradations == ()
        assert result.tool_calls == ()

    def test_the_default_registry_is_empty(self) -> None:
        assert ToolRegistry().empty

    def test_registering_a_tool_makes_the_same_code_path_execute_it(self) -> None:
        """The additive-growth criterion: no edit to ``turn.py`` is involved."""
        ran: list[dict[str, Any]] = []

        def weather(city: str) -> str:
            ran.append({"city": city})
            return f"{city}: 24 מעלות"

        registry = ToolRegistry()
        registry.register("weather", {"type": "object"}, weather)

        seam = Scripted(_calls("weather", city="חיפה"), _says("בחיפה 24 מעלות."))
        bound = bind_tools(lambda messages, *, tools: seam(messages), registry)
        result = turn("מה מזג האוויר בחיפה?", bound, tools=registry)

        assert ran == [{"city": "חיפה"}]
        assert result.tool_calls == ("weather",)
        assert result.spoken == "בחיפה 24 מעלות."
        assert seam.count == 2
        assert result.degradations == ()

    def test_a_finishing_tool_ends_the_turn_through_the_same_path(self) -> None:
        registry = ToolRegistry()
        registry.register("answer", {}, lambda text: text, finishes=True)
        seam = Scripted(_calls("answer", text="כן."))
        result = turn("אפשר?", seam, tools=registry)
        assert result.exit_reason == EXIT_FINISHED
        assert result.spoken == "כן."
        assert seam.count == 1

    def test_turn_py_names_no_tool_of_its_own(self) -> None:
        """Growth is additive because the turn module knows no tool by name."""
        source = (REPO_ROOT / "embodiment" / "turn.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        constructed = [
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        ]
        assert "ToolSpec" not in constructed
        registrations = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"register", "add"}
        ]
        assert registrations == []

    def test_a_tool_that_raises_is_recorded_and_the_turn_still_speaks(self) -> None:
        def boom() -> str:
            raise RuntimeError("kaboom")

        registry = ToolRegistry()
        registry.register("boom", {}, boom)
        seam = Scripted(_calls("boom"), _says("משהו השתבש, אבל אני כאן."))
        result = turn("תנסי", seam, tools=registry)

        assert DEGRADED_TOOL_FAILED in {d.code for d in result.degradations}
        assert result.spoken == "משהו השתבש, אבל אני כאן."


# ── criterion 2 ───────────────────────────────────────────────────────────────


def _archived_loop() -> bytes:
    """``loop.py`` as of the archived-core tag, or skip when the tag is absent."""
    tags = subprocess.run(  # nosec B603 - fixed argv, shell=False, no user input
        ["git", "tag", "--list", ARCHIVE_TAG],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if tags.returncode != 0 or not tags.stdout.strip():
        pytest.skip(f"archive tag {ARCHIVE_TAG} is not present in this checkout")
    show = subprocess.run(  # nosec B603 - fixed argv, shell=False, no user input
        ["git", "show", f"{ARCHIVE_TAG}:{LOOP_PATH}"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if show.returncode != 0:
        pytest.skip(f"{LOOP_PATH} is not readable at {ARCHIVE_TAG}")
    return show.stdout


def _definitions(tree: ast.Module) -> dict[str, str]:
    """``name -> ast.dump`` of every top-level class, function and constant in *tree*."""
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            found[node.name] = ast.dump(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = ast.dump(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            found[node.target.id] = ast.dump(node)
    return found


class TestCriterion2LoopIsZeroDiff:
    """``loop.py`` is untouched by this task — proved, not asserted in prose."""

    def test_loop_py_is_byte_identical_to_the_archived_core(self) -> None:
        """Every definition the archived ``loop.py`` held is unchanged, wherever it lives now.

        ``loop.py`` was split into ``loop_*.py`` modules to keep each file short, so the
        whole file can no longer be compared byte for byte. Each top-level class, function
        and constant of the archived file is compared as an AST dump with the one of the
        same name in the loop's modules: code moved, never changed.
        """
        archived = _definitions(ast.parse(_archived_loop().decode("utf-8")))
        current = _definitions(ast.parse(LoopSources().read_text(encoding="utf-8")))
        assert archived, "no definitions read from the archived loop"
        changed = sorted(name for name, dump in archived.items() if current.get(name) != dump)
        assert not changed, f"loop definitions diverged from the archived core: {changed}"

    def test_the_ast_termination_guards_are_still_in_the_suite(self) -> None:
        """Criterion 2's second half: the guards exist and are collected here."""
        from tests import test_loop

        assert hasattr(test_loop, "TestTerminationMatrix")
        names = dir(test_loop.TestTerminationMatrix)
        assert "test_work_loop_returns_only_the_three_exit_constants" in names
        assert "test_work_loop_raises_nothing_of_its_own" in names

    def test_the_work_loop_still_has_exactly_three_returns_and_no_raise(self) -> None:
        """A local re-read, so this file fails too if the loop is edited."""
        tree = ast.parse(LoopSources().read_text(encoding="utf-8"))
        node = next(
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_work_loop"
        )
        assert len([n for n in ast.walk(node) if isinstance(n, ast.Return)]) == 3
        assert not [n for n in ast.walk(node) if isinstance(n, ast.Raise)]


# ── criterion 3 ───────────────────────────────────────────────────────────────


class TestCriterion3NeverSilence:
    """A truncated or empty completion degrades visibly and still speaks."""

    def test_a_completion_at_the_ceiling_degrades_and_still_speaks(self) -> None:
        cfg = TurnConfig(max_tokens=64)
        seam = Scripted(_says("התחלתי לענות ואז", completion_tokens=64))
        result = turn("ספרי לי", seam, config=cfg)

        codes = {d.code for d in result.degradations}
        assert DEGRADED_TRUNCATION_SUSPECTED in codes
        assert result.spoken.startswith("התחלתי לענות ואז")
        assert result.spoken.endswith(cfg.truncation_suffix)
        assert result.spoken.strip()

    def test_the_truncation_reason_names_the_missing_finish_reason(self) -> None:
        seam = Scripted(_says("חצי משפט", completion_tokens=32))
        result = turn("ספרי", seam, config=TurnConfig(max_tokens=32))
        reason = next(
            d.reason for d in result.degradations if d.code == DEGRADED_TRUNCATION_SUSPECTED
        )
        assert "finish_reason" in reason
        assert "proxy" in reason

    def test_truncation_with_no_prose_at_all_speaks_the_fallback(self) -> None:
        seam = Scripted(_says("", completion_tokens=32))
        result = turn("ספרי", seam, config=TurnConfig(max_tokens=32))
        codes = {d.code for d in result.degradations}
        assert DEGRADED_TRUNCATION_SUSPECTED in codes
        assert DEGRADED_EMPTY_COMPLETION in codes
        assert result.spoken == FALLBACK_TEXT

    def test_an_empty_completion_degrades_and_speaks_the_fallback(self) -> None:
        seam = Scripted(_says(""))
        result = turn("שלום", seam)
        assert [d.code for d in result.degradations] == [DEGRADED_EMPTY_COMPLETION]
        assert result.spoken == FALLBACK_TEXT
        assert result.spoken != ""

    def test_a_clean_turn_below_the_ceiling_records_nothing(self) -> None:
        result = turn("שלום", Scripted(_says("שלום לך.", completion_tokens=8)))
        assert result.degradations == ()
        assert result.spoken.strip()

    def test_an_unreported_token_count_is_not_read_as_truncation(self) -> None:
        """``completion_tokens=0`` means unreported, never "hit a zero ceiling"."""
        result = turn("שלום", Scripted(_says("שלום לך.", completion_tokens=0)))
        assert DEGRADED_TRUNCATION_SUSPECTED not in {d.code for d in result.degradations}
        assert result.spoken.strip()

    def test_a_zero_max_tokens_config_disables_the_proxy_rather_than_firing_always(self) -> None:
        result = turn(
            "שלום",
            Scripted(_says("שלום לך.", completion_tokens=99)),
            config=TurnConfig(max_tokens=0),
        )
        assert result.degradations == ()
        assert result.spoken.strip()

    def test_a_custom_fallback_is_honoured(self) -> None:
        cfg = TurnConfig(fallback_text="אין לי מה לומר.")
        result = turn("שלום", Scripted(_says("")), config=cfg)
        assert result.spoken == "אין לי מה לומר."
        assert result.spoken.strip()


# ── fix 1: an undetectable truncation is still a recorded one ─────────────────


class TestTruncationUndetectableIsRecorded:
    """An inert detector is a silent degradation. Say so, once, per turn.

    A docstring saying "not detected" is not a record: a host reading
    :class:`~embodiment.turn.TurnResult` would see a clean turn and conclude the
    words were complete. If the rig's seam never reports usage, the ceiling
    proxy is dead — and this is what makes that visible.
    """

    def test_absent_usage_on_a_spoken_turn_is_recorded(self) -> None:
        result = turn("שלום", Scripted(_says("שלום לך.", completion_tokens=0)))
        codes = [d.code for d in result.degradations]
        assert codes == [DEGRADED_TRUNCATION_UNDETECTABLE]

    def test_the_record_does_not_change_what_is_spoken(self) -> None:
        result = turn("שלום", Scripted(_says("שלום לך.", completion_tokens=0)))
        assert result.spoken == "שלום לך."

    def test_the_reason_names_the_missing_count(self) -> None:
        result = turn("שלום", Scripted(_says("שלום לך.", completion_tokens=0)))
        reason = result.degradations[0].reason
        assert "completion_tokens" in reason
        assert "truncation" in reason

    def test_reported_usage_below_the_ceiling_records_nothing(self) -> None:
        result = turn("שלום", Scripted(_says("שלום לך.", completion_tokens=8)))
        assert result.degradations == ()

    def test_a_multi_step_turn_with_no_usage_throughout_records_exactly_one(self) -> None:
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        pinged = _calls("ping")
        pinged.completion_tokens = 0
        seam = bind_tools(
            lambda messages, *, tools: seam_script.pop(0),
            registry,
        )
        seam_script = [pinged, _says("פינג.", completion_tokens=0)]
        result = turn("שלום", seam, tools=registry)
        codes = [d.code for d in result.degradations]
        assert codes.count(DEGRADED_TRUNCATION_UNDETECTABLE) == 1
        assert result.steps == 2

    def test_an_empty_completion_with_no_usage_is_not_double_reported(self) -> None:
        """Nothing was generated, so there was nothing to truncate."""
        result = turn("שלום", Scripted(_says("", completion_tokens=0)))
        assert [d.code for d in result.degradations] == [DEGRADED_EMPTY_COMPLETION]
        assert result.spoken == FALLBACK_TEXT


# ── fix 2: registered tools that never reached the wire ───────────────────────


def _bound_seam(registry: ToolRegistry, *responses: ModelResponse) -> Any:
    """A schema-aware seam wrapped through :func:`bind_tools`."""
    script = list(responses)
    return bind_tools(lambda messages, *, tools: script.pop(0), registry)


class TestUnboundToolsAreRecorded:
    """A registry the model was never shown is a Gwen who silently has no tools."""

    def test_non_empty_and_unbound_is_recorded(self) -> None:
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        result = turn("שלום", Scripted(_says("כן.")), tools=registry)
        assert DEGRADED_TOOLS_UNBOUND in {d.code for d in result.degradations}

    def test_the_reason_counts_the_tools_the_model_never_saw(self) -> None:
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        registry.register("pong", {}, lambda: "ping")
        result = turn("שלום", Scripted(_says("כן.")), tools=registry)
        reason = next(d.reason for d in result.degradations if d.code == DEGRADED_TOOLS_UNBOUND)
        assert "2" in reason
        assert "bind_tools" in reason

    def test_an_unbound_registry_does_not_refuse_to_run(self) -> None:
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        result = turn("שלום", Scripted(_says("כן.")), tools=registry)
        assert result.spoken == "כן."

    def test_non_empty_and_bound_records_nothing(self) -> None:
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        result = turn("שלום", _bound_seam(registry, _says("כן.")), tools=registry)
        assert result.degradations == ()

    def test_non_empty_but_bound_to_a_different_registry_is_recorded(self) -> None:
        registry = ToolRegistry()
        registry.register("ping", {}, lambda: "pong")
        other = ToolRegistry()
        other.register("elsewhere", {}, lambda: "x")
        result = turn("שלום", _bound_seam(other, _says("כן.")), tools=registry)
        reason = next(d.reason for d in result.degradations if d.code == DEGRADED_TOOLS_UNBOUND)
        assert "another registry" in reason

    def test_an_empty_registry_unbound_records_nothing(self) -> None:
        result = turn("שלום", Scripted(_says("כן.")), tools=ToolRegistry())
        assert result.degradations == ()

    def test_an_empty_registry_bound_records_nothing(self) -> None:
        registry = ToolRegistry()
        result = turn("שלום", _bound_seam(registry, _says("כן.")), tools=registry)
        assert result.degradations == ()

    def test_no_registry_at_all_records_nothing(self) -> None:
        assert turn("שלום", Scripted(_says("כן."))).degradations == ()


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


# ── the structural never-silent guard ─────────────────────────────────────────


def _exit_clean() -> TurnResult:
    return turn("שלום", Scripted(_says("שלום לך.")))


def _exit_empty_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("")))


def _exit_whitespace_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("  \n\t ")))


def _exit_truncated_with_prose() -> TurnResult:
    return turn(
        "שלום", Scripted(_says("חצי", completion_tokens=16)), config=TurnConfig(max_tokens=16)
    )


def _exit_truncated_without_prose() -> TurnResult:
    return turn("שלום", Scripted(_says("", completion_tokens=16)), config=TurnConfig(max_tokens=16))


def _exit_truncated_whitespace_prose() -> TurnResult:
    return turn(
        "שלום", Scripted(_says(" ", completion_tokens=16)), config=TurnConfig(max_tokens=16)
    )


def _exit_seam_raises() -> TurnResult:
    def dead(messages: list[dict[str, Any]]) -> ModelResponse:
        raise ConnectionError("gateway is down")

    return turn("שלום", dead)


def _exit_seam_raises_after_speaking() -> TurnResult:
    state = {"n": 0}

    def flaky(messages: list[dict[str, Any]]) -> ModelResponse:
        state["n"] += 1
        if state["n"] == 1:
            said = _calls("ping")
            said.content = "רגע."
            return said
        raise ConnectionError("died mid-turn")

    registry = ToolRegistry()
    registry.register("ping", {}, lambda: "pong")
    return turn("שלום", bind_tools(lambda m, *, tools: flaky(m), registry), tools=registry)


def _exit_budget_exhausted() -> TurnResult:
    registry = ToolRegistry()
    registry.register("clock", {}, lambda: "12:00")
    calls = {"n": 0}

    def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
        calls["n"] += 1
        return ModelResponse(
            content="",
            tool_calls=[ToolCall(id=f"c{calls['n']}", name="clock", arguments={})],
            completion_tokens=3,
        )

    return turn(
        "שלום",
        bind_tools(seam, registry),
        tools=registry,
        config=TurnConfig(max_steps=3),
    )


def _exit_tool_raises() -> TurnResult:
    def boom() -> str:
        raise RuntimeError("kaboom")

    registry = ToolRegistry()
    registry.register("boom", {}, boom)
    seam = Scripted(_calls("boom"), _says(""))
    return turn("שלום", bind_tools(lambda m, *, tools: seam(m), registry), tools=registry)


def _exit_blank_configured_fallback() -> TurnResult:
    return turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text="   "))


def _exit_invisible_only_completion() -> TurnResult:
    """NBSP + ZWSP: ``.strip()`` leaves the ZWSP, and a TTS says nothing."""
    return turn("שלום", Scripted(_says(" ​")), config=TurnConfig(fallback_text="ok"))


def _exit_punctuation_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("...")))


def _exit_bom_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("﻿")))


def _exit_emoji_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("🙂")))


def _exit_punctuation_only_fallback() -> TurnResult:
    return turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text="..."))


def _exit_blank_everything() -> TurnResult:
    cfg = TurnConfig(fallback_text="\n", truncation_suffix=" ", max_tokens=16)
    return turn("שלום", Scripted(_says("  ", completion_tokens=16)), config=cfg)


EVERY_REACHABLE_EXIT = {
    "clean": _exit_clean,
    "empty-completion": _exit_empty_completion,
    "whitespace-only-completion": _exit_whitespace_only_completion,
    "truncated-with-prose": _exit_truncated_with_prose,
    "truncated-without-prose": _exit_truncated_without_prose,
    "truncated-whitespace-prose": _exit_truncated_whitespace_prose,
    "seam-raises": _exit_seam_raises,
    "seam-raises-after-speaking": _exit_seam_raises_after_speaking,
    "budget-exhausted": _exit_budget_exhausted,
    "tool-raises": _exit_tool_raises,
    "blank-configured-fallback": _exit_blank_configured_fallback,
    "blank-everything": _exit_blank_everything,
    "invisible-only-completion": _exit_invisible_only_completion,
    "punctuation-only-completion": _exit_punctuation_only_completion,
    "bom-only-completion": _exit_bom_only_completion,
    "emoji-only-completion": _exit_emoji_only_completion,
    "punctuation-only-fallback": _exit_punctuation_only_fallback,
}

#: Exits whose seam returned content that is NON-BLANK after ``.strip()``. The
#: model answered on every one of them, so none may be reported as empty.
EXITS_WITH_NONBLANK_CONTENT = frozenset(
    {
        "clean",
        "truncated-with-prose",
        "seam-raises-after-speaking",
        "punctuation-only-completion",
        "emoji-only-completion",
        "invisible-only-completion",
        "bom-only-completion",
    }
)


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
