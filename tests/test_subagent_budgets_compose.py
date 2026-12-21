"""Part of the subagent tests (split from test_subagent.py)."""

from __future__ import annotations

from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.loop import (
    DEGRADED_SPAWN_FAILED,
    DEGRADED_SPAWN_UNAVAILABLE,
    EXIT_BUDGET,
    EXIT_FINISHED,
    LoopControls,
    run,
)
from embodiment.subagent import (
    NO_SPAWNS,
    SPAWN_FAILED,
    SPAWN_GRANTED,
    SPAWN_REFUSED_ALLOWANCE,
    SPAWN_REFUSED_BUDGET,
    SPAWN_REFUSED_SEAM,
    SubagentResult,
)
from tests._subagent_support import (
    DelegatingExecutor,
    RecordingSeam,
    Scripted,
    _call,
    _drive,
    _Rig,
    _task,
    _turn,
)


class TestBudgetsCompose:
    """``max_steps`` keeps meaning what it says once children exist."""

    @pytest.mark.parametrize("max_steps", [2, 3, 4, 6, 9, 14])
    def test_the_parents_budget_bounds_every_turn_in_the_tree(self, max_steps: int) -> None:
        rig = _Rig(child_turns=3)
        parent = Scripted(_turn(_call("delegate")), _turn(_call("finish", cid="cf")))
        executor = DelegatingExecutor()

        def counted(messages: list[dict[str, Any]]) -> ModelResponse:
            rig.completions += 1
            return parent(messages)

        outcome = run(
            counted,
            _task(),
            executor=executor,
            max_steps=max_steps,
            subagent=rig,
            spawn_allowance=2,
            controls=LoopControls(synthesis=False),
        )
        assert rig.completions <= max_steps, "a child bought turns the parent never had"
        spent = outcome.result.stats.model_turns + outcome.child_model_turns
        assert spent == rig.completions
        assert spent <= max_steps

    def test_a_child_is_offered_only_what_the_parent_has_left(self) -> None:
        seam = RecordingSeam(SubagentResult(model_turns=0))
        run(
            Scripted(_turn(_call("delegate")), _turn(_call("finish", cid="cf"))),
            _task(),
            executor=DelegatingExecutor(),
            max_steps=6,
            subagent=seam,
            spawn_allowance=1,
            controls=LoopControls(synthesis=False),
        )
        # 6 turns of reading budget, one already spent on the delegating turn.
        assert seam.calls[0].max_steps == 5

    def test_the_synthesis_reserve_is_never_lent_to_a_child(self) -> None:
        seam = RecordingSeam(SubagentResult(model_turns=0))
        run(
            Scripted(_turn(_call("delegate")), _turn(_call("finish", cid="cf"))),
            _task(),
            executor=DelegatingExecutor(),
            max_steps=6,
            subagent=seam,
            spawn_allowance=1,
            controls=LoopControls(synthesis=True),
        )
        # Reading budget is 5 with synthesis armed; one turn already spent.
        assert seam.calls[0].max_steps == 4

    def test_child_turns_are_reported_apart_from_the_parents_own(self) -> None:
        """The artifact never claims the parent took turns it did not take."""
        seam = RecordingSeam(SubagentResult(model_turns=4))
        outcome = run(
            Scripted(_turn(_call("delegate")), _turn(_call("finish", cid="cf"))),
            _task(),
            executor=DelegatingExecutor(),
            max_steps=12,
            subagent=seam,
            spawn_allowance=1,
            controls=LoopControls(synthesis=False),
        )
        assert outcome.result.stats.model_turns == 2
        assert outcome.child_model_turns == 4

    def test_a_child_that_eats_the_budget_ends_the_parent_on_budget(self) -> None:
        seam = RecordingSeam(SubagentResult(model_turns=99))
        outcome = run(
            Scripted(_turn(_call("delegate"))),
            _task(),
            executor=DelegatingExecutor(),
            max_steps=6,
            subagent=seam,
            spawn_allowance=1,
            controls=LoopControls(synthesis=False),
        )
        assert outcome.exit_reason == EXIT_BUDGET
        assert outcome.result.stats.model_turns == 1

    def test_an_overspending_seam_is_charged_in_full_and_recorded(self) -> None:
        """Clamping would make the bound quietly mean less than it says."""
        seam = RecordingSeam(SubagentResult(model_turns=40))
        outcome = run(
            Scripted(_turn(_call("delegate"))),
            _task(),
            executor=DelegatingExecutor(),
            max_steps=6,
            subagent=seam,
            spawn_allowance=1,
            controls=LoopControls(synthesis=False),
        )
        assert outcome.child_model_turns == 40
        assert any(d.code == DEGRADED_SPAWN_FAILED for d in outcome.degradations)
        assert any("of a 5-turn grant" in d.reason for d in outcome.degradations)

    def test_no_turns_left_refuses_the_spawn_rather_than_borrowing(self) -> None:
        outcome = run(
            Scripted(_turn(_call("delegate"))),
            _task(),
            executor=DelegatingExecutor(),
            max_steps=1,
            subagent=RecordingSeam(SubagentResult(model_turns=1)),
            spawn_allowance=3,
            controls=LoopControls(synthesis=False),
        )
        assert [r.outcome for r in outcome.spawns] == [SPAWN_REFUSED_BUDGET]
        assert outcome.child_model_turns == 0


# ── 5. the bound holds on real, recursive drives ──────────────────────────────


class TestRecursionTerminates:
    """A maximally greedy tree of REAL drives, run to completion."""

    @pytest.mark.parametrize("allowance", [0, 1, 2, 3, 4])
    def test_a_greedy_tree_matches_the_structural_bound(self, allowance: int) -> None:
        rig = _Rig(greedy=True)
        executor = DelegatingExecutor()
        outcome = run(
            rig._complete,
            _task(),
            executor=executor,
            max_steps=400,
            subagent=rig,
            spawn_allowance=allowance,
            controls=LoopControls(synthesis=False, incompletion=False, write_intent=False),
        )
        assert outcome.exit_reason == EXIT_FINISHED
        assert len(rig.drives) == 2**allowance - 1, "the subtree bound was not the closed form"
        assert rig.max_depth == allowance, "the depth bound was not the root's allowance"
        assert outcome.spawn_allowance_remaining == NO_SPAWNS or allowance == 0

    def test_the_greedy_tree_spends_what_the_ledger_says_it_spent(self) -> None:
        rig = _Rig(greedy=True)
        outcome = run(
            rig._complete,
            _task(),
            executor=DelegatingExecutor(),
            max_steps=400,
            subagent=rig,
            spawn_allowance=3,
            controls=LoopControls(synthesis=False, incompletion=False, write_intent=False),
        )
        spent = outcome.result.stats.model_turns + outcome.child_model_turns
        assert spent == rig.completions
        assert spent <= 400

    def test_a_tight_budget_bounds_the_tree_even_with_allowance_to_spare(self) -> None:
        """The two bounds are independent: either one alone terminates the tree."""
        rig = _Rig(greedy=True)
        outcome = run(
            rig._complete,
            _task(),
            executor=DelegatingExecutor(),
            max_steps=5,
            subagent=rig,
            spawn_allowance=8,
            controls=LoopControls(synthesis=False, incompletion=False, write_intent=False),
        )
        assert rig.completions <= 5
        assert outcome.result.stats.model_turns + outcome.child_model_turns <= 5


# ── 6. allowance zero blocks spawning ─────────────────────────────────────────


class TestZeroAllowanceCannotSpawn:
    """The floor of the decrement, and the default every host starts from."""

    def test_the_default_drive_may_not_delegate(self) -> None:
        seam = RecordingSeam(SubagentResult())
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            subagent=seam,
            controls=LoopControls(synthesis=False),
        )
        assert seam.calls == [], "a default drive spawned a child"
        assert [r.outcome for r in outcome.spawns] == [SPAWN_REFUSED_ALLOWANCE]

    def test_an_exhausted_allowance_stops_the_next_spawn(self) -> None:
        seam = RecordingSeam(SubagentResult(model_turns=0))
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("delegate", cid="c2")),
            _turn(_call("finish", cid="cf")),
            subagent=seam,
            spawn_allowance=1,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )
        assert [r.outcome for r in outcome.spawns] == [SPAWN_GRANTED, SPAWN_REFUSED_ALLOWANCE]
        assert len(seam.calls) == 1
        assert outcome.spawn_allowance_remaining == NO_SPAWNS

    def test_a_refusal_on_the_bound_is_not_recorded_as_a_degradation(self) -> None:
        """The design working is not a breakage; a ledger must not claim one."""
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            subagent=RecordingSeam(SubagentResult()),
            controls=LoopControls(synthesis=False),
        )
        assert outcome.spawns[0].outcome == SPAWN_REFUSED_ALLOWANCE
        assert outcome.degradations == []

    def test_the_refusal_reaches_the_acting_model_as_text(self) -> None:
        """A model whose delegation vanished would wait forever for the work."""
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            subagent=RecordingSeam(SubagentResult()),
            controls=LoopControls(synthesis=False),
        )
        step = outcome.result.steps[0]
        assert step.ok is False
        assert "refused-allowance" in step.result


# ── 7. the seam's own failure modes (C3) ──────────────────────────────────────


class TestDelegationFailsVisibly:
    """Every non-nominal delegation records a host-visible transition."""

    def _run(self, seam: Any) -> Any:
        return _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            subagent=seam,
            spawn_allowance=2,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )

    def test_a_spawn_with_no_seam_wired_degrades(self) -> None:
        outcome = self._run(None)
        assert [r.outcome for r in outcome.spawns] == [SPAWN_REFUSED_SEAM]
        assert [d.code for d in outcome.degradations] == [DEGRADED_SPAWN_UNAVAILABLE]

    def test_an_unwired_host_is_turned_away_before_anything_is_minted(self) -> None:
        """No record may claim a grant to a child that was never built."""
        outcome = self._run(None)
        record = outcome.spawns[0]
        assert record.child_task_id is None
        assert record.allowance_granted is None
        assert record.steps_granted is None
        assert "allowance_granted" not in record.to_dict()
        # ...and the allowance is intact, because no spawn happened.
        assert outcome.spawn_allowance_remaining == 2

    def test_a_seam_returning_none_degrades_rather_than_faking_a_child(self) -> None:
        outcome = self._run(RecordingSeam(None))
        assert [r.outcome for r in outcome.spawns] == [SPAWN_REFUSED_SEAM]
        assert [d.code for d in outcome.degradations] == [DEGRADED_SPAWN_UNAVAILABLE]

    def test_a_malformed_spawn_value_costs_one_step_and_never_aborts_the_drive(self) -> None:
        """The executor is injected host code, so ``spawn`` can be any object.

        ``_delegate`` used to dereference ``.role``/``.allowance`` immediately,
        so a host returning the wrong type raised ``AttributeError`` out of the
        loop as ``LoopAborted`` — a **fourth way out**, contradicting this
        module's own contract that a refused or failed spawn costs exactly one
        self-correcting step. Found by a review bot on PR #19 and reproduced
        before the fix.
        """
        from embodiment.loop import ToolOutcome

        class MalformedSpawnExecutor:
            def schema(self) -> list:
                return []

            def execute(self, name: str, arguments: dict) -> Any:
                if name == "finish":
                    return ToolOutcome(result="done", finished=True, finish_summary="done")
                # A plain dict, not a SpawnRequest — the host got it wrong.
                return ToolOutcome(result="ok", spawn={"role": "x", "allowance": 1})

        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            executor=MalformedSpawnExecutor(),
            subagent=RecordingSeam(None),
            spawn_allowance=2,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )
        assert [r.outcome for r in outcome.spawns] == [SPAWN_REFUSED_SEAM]
        assert [d.code for d in outcome.degradations] == [DEGRADED_SPAWN_UNAVAILABLE]
        # The step is recorded, non-ok, and the drive survived it.
        assert [s.ok for s in outcome.result.steps if s.tool == "delegate"] == [False]
        # Nothing was minted for a request that could not even be read.
        record = outcome.spawns[0]
        assert record.role is None
        assert record.child_task_id is None
        assert outcome.spawn_allowance_remaining == 2

    def test_a_raising_seam_costs_one_step_and_never_aborts_the_drive(self) -> None:
        outcome = self._run(RecordingSeam(RuntimeError("child harness down")))
        assert outcome.exit_reason == EXIT_FINISHED
        assert [r.outcome for r in outcome.spawns] == [SPAWN_FAILED]
        assert [d.code for d in outcome.degradations] == [DEGRADED_SPAWN_FAILED]
        assert "child harness down" in outcome.result.steps[0].result

    def test_a_seam_returning_the_wrong_shape_degrades(self) -> None:
        outcome = self._run(RecordingSeam("just a string"))
        assert [r.outcome for r in outcome.spawns] == [SPAWN_FAILED]
        assert [d.code for d in outcome.degradations] == [DEGRADED_SPAWN_FAILED]

    def test_a_child_that_ran_but_carried_no_artifact_is_still_charged(self) -> None:
        outcome = self._run(RecordingSeam(SubagentResult(sub_result=None, model_turns=2)))
        assert outcome.spawns[0].outcome == SPAWN_GRANTED
        assert outcome.child_model_turns == 2
        assert outcome.result.sub_results == []

    def test_a_non_subresult_artifact_is_recorded_rather_than_stored(self) -> None:
        outcome = self._run(RecordingSeam(SubagentResult(sub_result={"nope": 1}, model_turns=1)))
        assert outcome.spawns[0].outcome == SPAWN_GRANTED
        assert outcome.result.sub_results == []
        assert [d.code for d in outcome.degradations] == [DEGRADED_SPAWN_FAILED]

    def test_a_spawn_attempt_spends_the_allowance_even_when_it_fails(self) -> None:
        """A flaky seam cannot retry its way past the bound."""
        seam = RecordingSeam(RuntimeError("down"))
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("delegate", cid="c2")),
            _turn(_call("finish", cid="cf")),
            subagent=seam,
            spawn_allowance=1,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )
        assert [r.outcome for r in outcome.spawns] == [SPAWN_FAILED, SPAWN_REFUSED_ALLOWANCE]
