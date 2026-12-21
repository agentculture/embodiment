"""Tests for :mod:`embodiment.loop` — the bounded tool loop (task t4).

Organised around the four things the extraction has to prove:

1. **Injection only** — the loop is driven by an injected ``complete`` callable
   and an injected tool-executor protocol, and imports nothing but stdlib +
   ``embodiment.*`` at module scope (no front module, no colleague, no shell).
2. **Termination is an honesty condition** — exactly three exit paths (model
   finish, an empty tool-call turn, the ``max_steps`` budget), proved both
   behaviourally and structurally (an AST read of ``_work_loop``), plus the
   proof that hooks add none and cannot extend the budget.
3. **The hook lifecycle** — four events, only ``pre_tool`` control-bearing.
4. **Presence and degradation** — an optional :class:`PresenceSink` binding that
   is byte-identical when absent or inactive, and a C3 ledger in which every
   degradation records a host-visible transition.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from embodiment.contract import ERROR, INCOMPLETE, OK, WorkAborted
from embodiment.loop import (
    EXIT_ABORTED,
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_REASONS,
    EXIT_STOPPED,
    LoopAborted,
    run,
)
from tests._loop_support import (
    _LOOP_SRC,
    MinimalExecutor,
    Scripted,
    _call,
    _drive,
    _exit_returning_functions,
    _imported_modules,
    _reading_executor,
    _task,
    _turn,
    _work_loop_node,
)


class TestImportPosture:
    """C1/C2: stdlib + embodiment only, no front module, no colleague, no shell."""

    def test_module_scope_imports_are_stdlib_or_embodiment(self):
        import sys

        for module in _imported_modules():
            top = module.split(".")[0]
            assert (
                top == "__future__" or top in sys.stdlib_module_names or top == "embodiment"
            ), module

    def test_imports_no_front_module(self):
        modules = _imported_modules()
        assert not any(m.startswith(("embodiment.cli", "embodiment.explain")) for m in modules)

    def test_imports_no_presence_engine(self):
        """Presence consumes the loop, never the reverse — the direction is one-way."""
        assert "embodiment.presence_engine" not in _imported_modules()

    def test_imports_no_colleague(self):
        assert not any(m.split(".")[0] == "colleague" for m in _imported_modules())

    def test_no_shell_coupling(self):
        """C6: tools reach the loop ONLY through the injected executor protocol."""
        source = _LOOP_SRC.read_text(encoding="utf-8")
        for token in ("shell_cli", "shell-cli", "subprocess", "os.system", "shlex"):
            assert token not in source, token

    def test_no_bare_suppress_of_everything(self):
        """C3: nothing degrades silently — no ``except: pass``, no bare suppress."""
        tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                body = node.body
                assert not (len(body) == 1 and isinstance(body[0], ast.Pass)), ast.dump(node)

    def test_executor_is_required(self):
        complete = Scripted(_turn())
        task = _task()
        with pytest.raises(TypeError):
            run(complete, task, max_steps=3)  # type: ignore[call-arg]

    def test_a_minimal_duck_typed_executor_drives_a_whole_run(self):
        executor = MinimalExecutor()
        outcome = _drive(_turn(_call("finish")), executor=executor)
        assert outcome.exit_reason == EXIT_FINISHED
        assert outcome.result.summary == "all done"
        assert executor.seen == [("finish", {})]

    def test_the_loop_never_constructs_its_own_tools(self):
        """No default executor: the host owns the tool surface, always."""
        source = _LOOP_SRC.read_text(encoding="utf-8")
        assert "executor = executor or" not in source

    def test_the_subagent_capability_arrived_through_an_embodiment_import(self):
        """Stated positively: new capability enters as a seam, never a new dep.

        Delegation is the first capability added to this module since the
        extraction, so it is the first test of whether the import pin above is
        load-bearing or decorative. It came from ``embodiment.subagent``, which
        itself imports nothing but stdlib and the contract.
        """
        import sys

        modules = _imported_modules()
        assert "embodiment.subagent" in modules
        seam = Path(_LOOP_SRC).parent / "subagent.py"
        seam_tree = ast.parse(seam.read_text(encoding="utf-8"))
        for node in ast.walk(seam_tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                top = name.split(".")[0]
                assert top == "__future__" or top in sys.stdlib_module_names or top == "embodiment"


class TestTheDepthBoundIsPinnedInTheLoopToo:
    """loop.py's half of the structural depth bound (the seam's half is in
    ``tests/test_subagent.py``): this module computes no allowance of its own.

    The bound is only structural if BOTH halves hold. The seam can be as
    careful as it likes about ``attenuate`` while the loop quietly writes
    ``ctx.allowance = 99`` beside it, so the loop's writes are pinned here,
    where the rest of loop.py's AST pins live.
    """

    def test_every_allowance_write_passes_through_attenuate(self):
        tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
        writes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Attribute) and t.attr == "allowance" for t in node.targets)
        ]
        assert writes, "expected the loop to decrement an allowance somewhere"
        for node in writes:
            assert isinstance(node.value, ast.Call), ast.dump(node)
            assert isinstance(node.value.func, ast.Name), ast.dump(node)
            assert node.value.func.id == "attenuate", ast.dump(node)

    def test_no_allowance_is_ever_augmented(self):
        """``ctx.allowance += 1`` is the edit this pin exists to stop."""
        for node in ast.walk(ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))):
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Attribute):
                assert node.target.attr != "allowance", ast.dump(node)

    def test_the_zero_gate_is_checked_before_a_child_is_minted(self):
        """A drive at ``NO_SPAWNS`` is turned away before anything is built."""
        tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
        delegate = next(
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_delegate"
        )
        gates = [
            n.lineno
            for n in ast.walk(delegate)
            if isinstance(n, ast.Compare)
            and any(isinstance(c, ast.Name) and c.id == "NO_SPAWNS" for c in n.comparators)
        ]
        mints = [
            n.lineno
            for n in ast.walk(delegate)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "child_call"
        ]
        assert gates
        assert mints
        assert min(gates) < min(mints)


class TestTerminationMatrix:
    """Three exits, no fourth — the honesty condition."""

    def test_model_finish(self):
        outcome = _drive(_turn(_call("read_file", path="a"), _call("finish")))
        assert outcome.exit_reason == EXIT_FINISHED
        assert outcome.result.status == OK
        assert outcome.result.not_finished is False
        assert outcome.result.stopped_without_finish is False

    def test_empty_tool_call_turn(self):
        """A prose turn is nudged once, then the loop stops."""
        outcome = _drive(_turn(content="I think that's it."), max_steps=10)
        assert outcome.exit_reason == EXIT_STOPPED
        assert outcome.result.stopped_without_finish is True
        assert outcome.result.status == INCOMPLETE

    def test_empty_tool_call_turn_takes_the_nudge_first(self):
        complete = Scripted(_turn(content="hmm"), _turn(_call("finish")))
        outcome = run(complete, _task(), executor=_reading_executor(), max_steps=10)
        assert outcome.exit_reason == EXIT_FINISHED
        assert complete.turns == 2
        nudged = complete.calls[1][-1]
        assert nudged["role"] == "user"
        assert "finish" in nudged["content"]

    def test_max_steps_budget(self):
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=3)
        assert outcome.exit_reason == EXIT_BUDGET
        assert outcome.result.not_finished is True
        assert outcome.result.stats.model_turns == 3
        assert outcome.result.status == INCOMPLETE

    @pytest.mark.parametrize("max_steps", [0, 1, 2, 3, 7])
    def test_completions_never_exceed_the_budget(self, max_steps):
        """The synthesis turn is reserved out of max_steps, never added to it."""
        complete = Scripted(_turn(_call("read_file", path="a")))
        outcome = run(complete, _task(), executor=_reading_executor(), max_steps=max_steps)
        assert complete.turns <= max(1, max_steps)
        assert outcome.result.stats.model_turns == complete.turns

    def test_budget_of_zero_still_runs_at_least_one_turn(self):
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=0)
        assert outcome.exit_reason == EXIT_BUDGET
        assert outcome.result.stats.model_turns == 1

    @pytest.mark.parametrize(
        "responses,max_steps",
        [
            ((_turn(_call("finish")),), 5),
            ((_turn(content="prose"),), 5),
            ((_turn(_call("read_file", path="a")),), 2),
            ((_turn(_call("nope")),), 2),
            ((_turn(),), 3),
        ],
    )
    def test_every_scenario_exits_through_one_of_the_three(self, responses, max_steps):
        outcome = _drive(*responses, max_steps=max_steps)
        assert outcome.exit_reason in EXIT_REASONS

    def test_exit_reasons_has_exactly_three_members(self):
        assert EXIT_REASONS == (EXIT_FINISHED, EXIT_STOPPED, EXIT_BUDGET)
        assert len(set(EXIT_REASONS)) == 3

    def test_module_declares_exactly_three_exit_constants(self):
        tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
        names = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.startswith("EXIT_"):
                        names.add(target.id)
        # EXIT_ABORTED is deliberately included: it is NOT a loop exit. The
        # loop never returns it (proved below); only run() sets it when a seam
        # raised and the loop never reached an exit decision at all.
        assert names == {
            "EXIT_FINISHED",
            "EXIT_STOPPED",
            "EXIT_BUDGET",
            "EXIT_REASONS",
            "EXIT_ABORTED",
        }

    def test_work_loop_can_never_return_the_aborted_marker(self):
        """The fourth constant must not become a fourth exit."""
        tree = ast.parse(_LOOP_SRC.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_work_loop":
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Name):
                        assert inner.value.id != "EXIT_ABORTED"

    def test_exit_reasons_still_excludes_the_aborted_marker(self):
        assert EXIT_ABORTED not in EXIT_REASONS

    def test_work_loop_returns_only_the_three_exit_constants(self):
        """Structural proof that no fourth exit path exists."""
        returned = set()
        for node in ast.walk(_work_loop_node()):
            if isinstance(node, ast.Return):
                assert isinstance(node.value, ast.Name), ast.dump(node)
                returned.add(node.value.id)
        assert returned == {"EXIT_FINISHED", "EXIT_STOPPED", "EXIT_BUDGET"}

    def test_work_loop_raises_nothing_of_its_own(self):
        """The only non-return way out is the injected seam's own exception."""
        assert not [n for n in ast.walk(_work_loop_node()) if isinstance(n, ast.Raise)]

    def test_an_unknown_tool_never_becomes_an_exit_path(self):
        """A broken tool-call channel costs budget, never a fourth exit."""
        outcome = _drive(_turn(_call("nope")), max_steps=4)
        assert outcome.exit_reason == EXIT_BUDGET
        assert outcome.result.stats.model_turns == 4
        assert all(step.ok is False for step in outcome.result.steps)

    def test_delegation_introduced_no_new_exit_producer(self):
        """The subagent seam is a STEP, not a fourth way out.

        Pinned as "which functions may return an ``EXIT_*`` constant" rather
        than as "``_work_loop`` has three returns", because the way a new
        capability would smuggle in an exit is by returning one from a helper
        the loop then propagates. The list is exactly three, and delegation is
        not on it.
        """
        assert _exit_returning_functions() == {
            "_work_loop",
            "_advance_turn",
            "_handle_no_tool_turn",
        }

    def test_the_delegation_helpers_return_no_exit_at_all(self):
        delegation = {"_delegate", "_run_child", "_charge_child", "_stamp_sub_result"}
        assert not (delegation & _exit_returning_functions())

    def test_a_raising_seam_is_not_a_loop_exit_but_a_preserved_partial(self):
        complete = Scripted(_turn(_call("read_file", path="a")), RuntimeError("engine down"))
        task = _task()
        executor = _reading_executor()
        with pytest.raises(LoopAborted) as excinfo:
            run(complete, task, executor=executor, max_steps=9)
        aborted = excinfo.value
        assert isinstance(aborted, WorkAborted)
        assert aborted.result.status == ERROR
        assert "engine down" in (aborted.result.error or "")
        assert len(aborted.result.steps) == 1  # partial work preserved
        assert aborted.outcome.result is aborted.result
        assert isinstance(aborted.__cause__, RuntimeError)
