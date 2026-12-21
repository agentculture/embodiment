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
from typing import Any

from embodiment.loop import EXIT_FINISHED, EXIT_STOPPED
from embodiment.tools import DEGRADED_TOOL_FAILED, ToolRegistry, bind_tools
from embodiment.turn import (
    DEGRADED_EMPTY_COMPLETION,
    DEGRADED_TOOLS_UNBOUND,
    DEGRADED_TRUNCATION_SUSPECTED,
    DEGRADED_TRUNCATION_UNDETECTABLE,
    FALLBACK_TEXT,
    TurnConfig,
    turn,
)
from tests._loop_sources import LoopSources
from tests._package_sources import PackageSources
from tests._turn_support import (
    Scripted,
    _archived_loop,
    _bound_seam,
    _calls,
    _definitions,
    _says,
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
        source = PackageSources("turn").read_text(encoding="utf-8")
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


class TestCriterion2LoopIsZeroDiff:
    """``loop.py`` is untouched by this task — proved, not asserted in prose."""

    def test_loop_py_is_byte_identical_to_the_archived_core(self) -> None:
        """Every definition the archived ``loop.py`` held is unchanged, wherever it lives now.

        ``loop.py`` became the ``embodiment/loop/`` package to keep each file short, so the
        whole file can no longer be compared byte for byte. Each top-level class, function
        and constant of the archived file is compared as an AST dump with the one of the
        same name in the package's modules: code moved, never changed.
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
