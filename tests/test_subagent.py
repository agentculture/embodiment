"""Tests for :mod:`embodiment.subagent` — delegation bounded by arithmetic (task t9).

Four things have to be proved, and the first is the one the plan calls the
hardest part of the lane:

1. **The depth bound is structural.** Recursion terminates because
   :func:`~embodiment.subagent.attenuate` strictly decrements and a drive at
   :data:`~embodiment.subagent.NO_SPAWNS` cannot spawn — provable by reading the
   source, exactly as the loop's three exits are. The AST reads below pin that
   the seam module contains **one** arithmetic operation (a subtraction of the
   literal ``1``), calls ``max`` nowhere, clamps only with ``min``, has no
   augmented assignment, and constructs a
   :class:`~embodiment.subagent.SubagentCall` in exactly one place in the whole
   package. The closed form ``2**a - 1`` is then checked against both a
   simulation of that rule and a live, maximally greedy tree of real drives.
2. **Budgets compose.** ``max_steps`` bounds the parent's model turns AND every
   turn its descendants report, so a subagent is not a fourth way past a stated
   bound. Counted across a whole tree with one shared counter.
3. **Attenuation only, never widening.** A child's allowance is strictly below
   its parent's, a request at or above the parent's is refused, a step request
   is clamped down, and the child's task/executor are the objects the parent
   built — passed through untouched, never widened.
4. **A drive that spawns nothing is byte-identical to today.** Pinned by a
   golden transcript captured from the pre-t9 loop:
   ``tests/goldens/spawn_free_drive.json``.
"""

from __future__ import annotations

import ast
from typing import Any, Optional

import pytest

from embodiment.subagent import (
    NO_SPAWNS,
    SpawnRequest,
    SubagentCall,
    as_count,
    attenuate,
    child_call,
)
from tests._subagent_support import (
    _PACKAGE,
    _SEAM_SRC,
    ChildExecutor,
    _calls_named,
    _function,
    _simulate,
    _task,
    _tree,
)

# ── 1. the allowance is arithmetic ────────────────────────────────────────────


class TestTheAllowanceArithmetic:
    """``attenuate`` is the depth bound; nothing else may produce an allowance."""

    @pytest.mark.parametrize("allowance", list(range(0, 12)))
    def test_a_child_is_always_strictly_below_its_parent(self, allowance: int) -> None:
        if allowance > NO_SPAWNS:
            assert attenuate(allowance) < allowance
        else:
            assert attenuate(allowance) == NO_SPAWNS

    def test_zero_is_the_fixed_point(self) -> None:
        assert attenuate(NO_SPAWNS) == NO_SPAWNS
        assert attenuate(attenuate(NO_SPAWNS)) == NO_SPAWNS

    @pytest.mark.parametrize("allowance", [0, 1, 2, 5, 9, 40])
    def test_the_chain_reaches_zero_in_at_most_allowance_generations(self, allowance: int) -> None:
        """THE termination argument, as a number rather than a promise."""
        remaining = allowance
        generations = 0
        while remaining > NO_SPAWNS:
            remaining = attenuate(remaining)
            generations += 1
            assert generations <= allowance, "the decrement failed to terminate"
        assert generations == allowance

    @pytest.mark.parametrize(
        "value,expected",
        [(0, 0), (3, 3), (-1, 0), (-99, 0), (None, 0), ("nope", 0), ("4", 4), (2.9, 2)],
    )
    def test_a_malformed_allowance_degrades_toward_no_delegation(
        self, value: Any, expected: int
    ) -> None:
        """The safe direction: unreadable means none, never unbounded."""
        assert as_count(value) == expected


class TestTheSubtreeIsBoundedNotJustTheNextGeneration:
    """The allowance bounds the WHOLE subtree — the claim c47 actually makes."""

    @pytest.mark.parametrize("allowance", [0, 1, 2, 3, 4, 5, 6])
    def test_the_greedy_tree_matches_the_closed_form(self, allowance: int) -> None:
        descendants, depth = _simulate(allowance)
        assert descendants == 2**allowance - 1
        assert depth == allowance

    def test_the_bound_is_fixed_before_the_first_spawn_happens(self) -> None:
        """A finite number, knowable from the root's declaration alone."""
        assert [_simulate(a)[0] for a in range(7)] == [0, 1, 3, 7, 15, 31, 63]


# ── 2. no widening, anywhere ──────────────────────────────────────────────────


class TestAttenuationOnly:
    """A child's reach only ever shrinks relative to its parent's."""

    def _child(self, **request_kw: Any) -> SubagentCall:
        request = SpawnRequest(task=_task(id="child"), executor=ChildExecutor(), **request_kw)
        return child_call(
            request,
            parent_allowance=3,
            parent_task_id="p",
            parent_lineage=("root",),
            turns_available=10,
        )

    def test_the_default_child_allowance_is_one_below_the_parent(self) -> None:
        assert self._child().allowance == 2

    @pytest.mark.parametrize("requested", [3, 4, 99, 10**6])
    def test_a_requested_allowance_at_or_above_the_parents_is_refused(self, requested: int) -> None:
        """The acceptance criterion, stated as the seam's own arithmetic."""
        child = self._child(allowance=requested)
        assert child.allowance == 2
        assert child.allowance < 3

    def test_a_requested_allowance_below_the_ceiling_is_honoured(self) -> None:
        """Narrowing further is the one thing a request may do."""
        assert self._child(allowance=0).allowance == NO_SPAWNS
        assert self._child(allowance=1).allowance == 1

    @pytest.mark.parametrize("requested", [11, 50, None])
    def test_a_step_request_can_never_exceed_what_the_parent_has_left(
        self, requested: Optional[int]
    ) -> None:
        assert self._child(max_steps=requested).max_steps == 10

    def test_a_step_request_below_what_remains_is_honoured(self) -> None:
        assert self._child(max_steps=2).max_steps == 2

    def test_the_task_and_executor_are_passed_through_untouched(self) -> None:
        """Tool boundaries are the injected surface's job, not this seam's."""
        executor = ChildExecutor()
        task = _task(id="child")
        child = child_call(
            SpawnRequest(task=task, executor=executor),
            parent_allowance=2,
            parent_task_id="p",
            parent_lineage=(),
            turns_available=4,
        )
        assert child.task is task
        assert child.executor is executor

    def test_lineage_is_the_depth_and_names_every_ancestor(self) -> None:
        child = child_call(
            SpawnRequest(task=_task(id="c"), executor=ChildExecutor()),
            parent_allowance=2,
            parent_task_id="p",
            parent_lineage=("root", "mid"),
            turns_available=4,
        )
        assert child.lineage == ("root", "mid", "p")
        assert child.depth == 3
        assert child.parent_task_id == "p"

    def test_a_root_call_has_no_parent(self) -> None:
        child = child_call(
            SpawnRequest(task=_task(id="c"), executor=ChildExecutor()),
            parent_allowance=1,
            parent_task_id="",
            parent_lineage=(),
            turns_available=1,
        )
        assert child.depth == 1
        assert child.parent_task_id == ""


class TestTheDepthBoundIsStructural:
    """Proved by reading the source, the same way the three exits are."""

    def test_the_seam_contains_exactly_one_arithmetic_operation(self) -> None:
        """One subtraction of the literal 1 — and therefore no way to grow."""
        ops = [n for n in ast.walk(_tree(_SEAM_SRC)) if isinstance(n, ast.BinOp)]
        assert len(ops) == 1, [ast.dump(op) for op in ops]
        assert isinstance(ops[0].op, ast.Sub), ast.dump(ops[0])
        assert isinstance(ops[0].right, ast.Constant)
        assert ops[0].right.value == 1

    def test_that_one_operation_lives_inside_attenuate(self) -> None:
        inside = [
            n
            for n in ast.walk(_function(_tree(_SEAM_SRC), "attenuate"))
            if isinstance(n, ast.BinOp)
        ]
        assert len(inside) == 1

    def test_the_seam_has_no_augmented_assignment(self) -> None:
        """``allowance += 1`` cannot be written here; there is no ``+=`` at all."""
        assert not [n for n in ast.walk(_tree(_SEAM_SRC)) if isinstance(n, ast.AugAssign)]

    def test_the_seam_never_calls_max(self) -> None:
        """``max`` is how a number grows past a ceiling. It is not called here."""
        assert not _calls_named(_tree(_SEAM_SRC), "max")

    def test_every_clamp_in_the_seam_is_a_min(self) -> None:
        tree = _tree(_SEAM_SRC)
        mins = _calls_named(tree, "min")
        assert len(mins) == 1
        assert _calls_named(_function(tree, "_narrow"), "min") == mins

    def test_a_subagent_call_is_constructed_in_exactly_one_place_in_the_package(self) -> None:
        """The only object that carries a child's reach has one producer."""
        found: list[str] = []
        for path in sorted(_PACKAGE.rglob("*.py")):
            for node in _calls_named(_tree(path), "SubagentCall"):
                found.append(f"{path.relative_to(_PACKAGE).as_posix()}:{node.lineno}")
        assert len(found) == 1, found
        assert found[0].startswith("subagent/")

    def test_that_construction_takes_its_allowance_from_the_decrement(self) -> None:
        """``allowance=_narrow(request.allowance, attenuate(parent_allowance))``."""
        tree = _tree(_SEAM_SRC)
        construction = _calls_named(_function(tree, "child_call"), "SubagentCall")[0]
        by_name = {kw.arg: kw.value for kw in construction.keywords}
        allowance = by_name["allowance"]
        assert isinstance(allowance, ast.Call)
        assert allowance.func.id == "_narrow"
        assert _calls_named(allowance, "attenuate"), ast.dump(allowance)

    # loop.py's half of the same bound — that it computes no allowance of its
    # own, never augments one, and checks the zero gate before minting — is
    # pinned beside the rest of loop.py's AST reads, in
    # ``tests/test_loop.py::TestTheDepthBoundIsPinnedInTheLoopToo``.

    def test_the_seam_imports_only_stdlib_and_the_contract(self) -> None:
        import sys

        modules: set[str] = set()
        for node in ast.walk(_tree(_SEAM_SRC)):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        assert modules <= {
            "__future__",
            "dataclasses",
            "typing",
            "embodiment.contract",
            "embodiment.subagent.record",
        }, modules
        for module in modules:
            top = module.split(".")[0]
            assert top == "__future__" or top in sys.stdlib_module_names or top == "embodiment"

    def test_the_guard_would_notice_a_widening_edit(self) -> None:
        """The AST reads above are only worth something if they can fail."""
        widened = ast.parse("def attenuate(a):\n    return a + 1\n")
        ops = [n for n in ast.walk(widened) if isinstance(n, ast.BinOp)]
        assert ops
        assert not isinstance(ops[0].op, ast.Sub)
        assert _calls_named(ast.parse("x = max(a, b)\n"), "max")
