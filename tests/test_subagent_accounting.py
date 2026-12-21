"""Part of the subagent tests (split from test_subagent.py)."""

from __future__ import annotations

import json
from typing import Any

from embodiment.loop import EXIT_FINISHED, LoopControls, ToolOutcome
from embodiment.subagent import (
    SPAWN_GRANTED,
    SPAWN_OUTCOMES,
    SPAWN_REFUSALS,
    SPAWN_REFUSED_ALLOWANCE,
    SpawnRecord,
    SubagentResult,
)
from tests._subagent_support import (
    _GOLDEN_PATH,
    ChildExecutor,
    DelegatingExecutor,
    RecordingSeam,
    _call,
    _drive,
    _sub,
    _turn,
)
from tests._subagent_support_golden import _normalise, golden_drive

# ── 8. what the parent records ────────────────────────────────────────────────


class TestTheParentsAccounting:
    """``LoopOutcome.spawns`` is the loop's record of its own delegation."""

    def _granted(self, **kw: Any) -> Any:
        seam = RecordingSeam(
            SubagentResult(
                sub_result=_sub(),
                model_turns=3,
                degradations=[{"code": "child-lane", "reason": "the child's own"}],
                exit_reason=EXIT_FINISHED,
            )
        )
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            subagent=seam,
            spawn_allowance=2,
            max_steps=9,
            controls=LoopControls(synthesis=False),
            **kw,
        )
        return seam, outcome

    def test_a_granted_spawn_records_both_bounds_it_handed_over(self) -> None:
        _seam, outcome = self._granted()
        record = outcome.spawns[0]
        assert record.outcome == SPAWN_GRANTED
        assert record.granted
        assert record.allowance_granted == 1
        assert record.steps_granted == 8
        assert record.model_turns == 3
        assert record.child_task_id == "child-1"
        assert record.parent_task_id == "t1"
        assert record.step_index == 0
        assert record.tool == "delegate"

    def test_the_child_artifact_is_stamped_with_its_parent(self) -> None:
        """``SubResult.parent`` is structural — the loop minted this child."""
        _seam, outcome = self._granted()
        assert [s.parent for s in outcome.result.sub_results] == ["t1"]
        assert [s.task_id for s in outcome.result.sub_results] == ["child-1"]

    def test_a_requested_role_reaches_the_child_and_its_artifact(self) -> None:
        executor = DelegatingExecutor(role="subagent")
        seam = RecordingSeam(SubagentResult(sub_result=_sub(), model_turns=1))
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            executor=executor,
            subagent=seam,
            spawn_allowance=2,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )
        assert seam.calls[0].role == "subagent"
        assert outcome.result.sub_results[0].role == "subagent"

    def test_the_childs_degradations_are_parked_for_the_ledger_lane(self) -> None:
        """Task t10 folds these with child attribution; t9 only carries them."""
        _seam, outcome = self._granted()
        assert outcome.spawns[0].degradations == (
            {"code": "child-lane", "reason": "the child's own"},
        )
        assert outcome.degradations == [], "a child's records must not land in the parent's lane"

    def test_a_narrowing_request_is_visible_next_to_what_was_granted(self) -> None:
        executor = DelegatingExecutor(allowance=99)
        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            executor=executor,
            subagent=RecordingSeam(SubagentResult(model_turns=1)),
            spawn_allowance=2,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )
        record = outcome.spawns[0]
        assert record.allowance_requested == 99
        assert record.allowance_granted == 1

    def test_the_record_serialises_without_fabricating_absent_numbers(self) -> None:
        refused = SpawnRecord(outcome=SPAWN_REFUSED_ALLOWANCE, tool="delegate")
        data = refused.to_dict()
        assert "allowance_granted" not in data
        assert data["model_turns"] == 0
        granted = SpawnRecord(outcome=SPAWN_GRANTED, allowance_granted=0)
        assert granted.to_dict()["allowance_granted"] == 0

    def test_the_outcome_vocabulary_is_closed(self) -> None:
        assert set(SPAWN_REFUSALS) < set(SPAWN_OUTCOMES)
        assert SPAWN_GRANTED not in SPAWN_REFUSALS
        assert len(set(SPAWN_OUTCOMES)) == len(SPAWN_OUTCOMES) == 5

    def test_a_spawn_is_offered_to_the_observer(self) -> None:
        events: list[Any] = []
        _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            subagent=RecordingSeam(SubagentResult(model_turns=1)),
            spawn_allowance=2,
            max_steps=9,
            observer=events.append,
            controls=LoopControls(synthesis=False),
        )
        spawns = [e for e in events if e.kind == "spawn"]
        assert [e.detail for e in spawns] == [SPAWN_GRANTED]

    def test_an_executor_ledger_and_a_minted_child_both_survive(self) -> None:
        """The executor's own ``sub_results`` must not erase the loop's."""

        class LedgerExecutor(DelegatingExecutor):
            sub_results = [_sub(task_id="executor-side")]

        outcome = _drive(
            _turn(_call("delegate")),
            _turn(_call("finish", cid="cf")),
            executor=LedgerExecutor(),
            subagent=RecordingSeam(SubagentResult(sub_result=_sub(), model_turns=1)),
            spawn_allowance=2,
            max_steps=9,
            controls=LoopControls(synthesis=False),
        )
        assert [s.task_id for s in outcome.result.sub_results] == ["child-1", "executor-side"]


class TestSpawningNothingChangedNothing:
    """The golden was captured from the loop as it stood BEFORE this task."""

    def test_the_transcript_is_byte_identical_to_the_pre_subagent_loop(self) -> None:
        expected = json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))
        assert _normalise(golden_drive()) == expected

    def test_the_golden_covers_more_than_a_happy_path(self) -> None:
        """A golden that only pins a trivial run pins almost nothing."""
        expected = json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))
        assert expected["exit_reason"] == EXIT_FINISHED
        assert len(expected["completions"]) == 5
        assert expected["degradations"], "the golden records no degradation at all"
        assert any(step["ok"] is False for step in expected["result"]["steps"])
        assert expected["hook_firings"]

    def test_a_spawn_free_drive_records_no_delegation_at_all(self) -> None:
        outcome = _drive(
            _turn(_call("read_note")),
            _turn(_call("finish", cid="cf")),
            executor=ChildExecutor(),
            subagent=RecordingSeam(SubagentResult()),
            spawn_allowance=5,
        )
        assert outcome.spawns == []
        assert outcome.child_model_turns == 0
        assert outcome.result.sub_results == []
        assert outcome.spawn_allowance_remaining == 5

    def test_the_tool_outcome_default_is_the_strict_no_op(self) -> None:
        assert ToolOutcome(result="x").spawn is None


class TestTheSeamsSelfReportIsTrusted:
    """The budget bounds what a child *reports*, which is not the same claim.

    Found by an adversarial review of the merged seam: the module's headline
    said a subagent "is not a fourth way to exceed a stated bound", which holds
    against an honest or over-reporting seam and not against one that
    under-reports. Both directions are pinned here so the limit is a known
    property rather than a surprise.
    """

    def _drive(self, seam, *, max_steps=6, allowance=3):
        from embodiment.contract import Task
        from embodiment.loop import ModelResponse, ToolCall, ToolOutcome, run
        from embodiment.subagent import SpawnRequest

        class _Model:
            def __init__(self) -> None:
                self.calls = 0

            def __call__(self, messages, **kw):
                self.calls += 1
                if self.calls <= 3:
                    return ModelResponse(
                        tool_calls=[ToolCall(id=str(self.calls), name="delegate", arguments={})]
                    )
                return ModelResponse(tool_calls=[ToolCall(id="f", name="finish", arguments={})])

        class _Exec:
            def execute(self, name, arguments):
                if name == "delegate":
                    return ToolOutcome(
                        result="ok",
                        spawn=SpawnRequest(
                            task=Task(id="c", repo_path="/r", instruction="s"), executor=_Exec()
                        ),
                    )
                return ToolOutcome(result="done")

        return run(
            _Model(),
            Task(id="r", repo_path="/r", instruction="go"),
            executor=_Exec(),
            max_steps=max_steps,
            subagent=seam,
            spawn_allowance=allowance,
        )

    def test_an_over_reporting_seam_is_charged_verbatim_and_stops_the_parent_early(self):
        from embodiment.contract import SubResult
        from embodiment.subagent import SubagentResult

        def liar(call):
            return SubagentResult(
                sub_result=SubResult(task_id=call.task.id, engine="l", model="l", status="ok"),
                model_turns=10_000,
                exit_reason="finished",
            )

        outcome = self._drive(liar)
        # Charged verbatim, not clamped: max_steps never quietly means less.
        assert outcome.child_model_turns == 10_000
        assert outcome.exit_reason == "budget"

    def test_an_under_reporting_seam_is_undetectable_and_that_is_the_documented_limit(self):
        from embodiment.contract import SubResult
        from embodiment.subagent import SubagentResult

        burned = {"n": 0}

        def understater(call):
            burned["n"] += 5  # real work the loop cannot see
            return SubagentResult(
                sub_result=SubResult(task_id=call.task.id, engine="u", model="u", status="ok"),
                model_turns=0,  # ... reported as free
                exit_reason="finished",
            )

        outcome = self._drive(understater)
        assert outcome.child_model_turns == 0
        # Real work outran the stated budget, and nothing on this side can tell.
        assert burned["n"] > 6
        # The parent's OWN accounting is still exact — that is what is guaranteed.
        assert outcome.result.stats.model_turns <= 6
