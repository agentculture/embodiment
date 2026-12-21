"""Part of the loop tests (split from test_loop.py)."""

from __future__ import annotations

from typing import Any

from embodiment.contract import INCOMPLETE, NO_RESULT_PRODUCED, OK
from embodiment.loop import (
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_STOPPED,
    Boundary,
    LoopControls,
    ToolOutcome,
    run,
)
from tests._loop_support import (
    FakeExecutor,
    Scripted,
    _call,
    _comparable,
    _drive,
    _reading_executor,
    _task,
    _turn,
)

# ── 8. result shaping ─────────────────────────────────────────────────────────


class TestResultShaping:
    def test_usage_and_turn_accounting(self):
        complete = Scripted(
            _turn(
                _call("read_file", path="a"),
                prompt_tokens=10,
                completion_tokens=4,
                reasoning="thinking",
                content="reading",
            ),
            _turn(_call("finish"), prompt_tokens=20, completion_tokens=6),
        )
        outcome = run(complete, _task(), executor=_reading_executor(), max_steps=5)
        assert outcome.result.usage.prompt_tokens == 30
        assert outcome.result.usage.completion_tokens == 10
        assert outcome.result.stats.model_turns == 2
        assert outcome.result.stats.reasoning_chars == len("thinking")
        assert outcome.result.stats.answer_chars == len("reading")

    def test_stats_are_finalized_on_every_exit_path(self):
        for responses, steps in (
            ((_turn(_call("finish")),), 5),
            ((_turn(content="prose"),), 5),
            ((_turn(_call("read_file", path="a")),), 2),
        ):
            outcome = _drive(*responses, max_steps=steps)
            assert outcome.result.stats.request == "do the thing"
            assert outcome.result.stats.started_at
            assert outcome.result.stats.duration_seconds >= 0

    def test_model_id_is_recorded_when_threaded(self):
        outcome = _drive(_turn(_call("finish")), model="gwen-cortex")
        assert outcome.result.stats.model == "gwen-cortex"

    def test_summary_falls_back_to_last_substantive_content(self):
        outcome = _drive(
            _turn(_call("read_file", path="a"), content="I found the bug in a.py"),
            max_steps=1,
            controls=LoopControls(synthesis=False),
        )
        assert outcome.result.summary == "I found the bug in a.py"

    def test_summary_falls_back_to_the_sentinel_when_nothing_was_produced(self):
        outcome = _drive(
            _turn(_call("read_file", path="a")),
            max_steps=1,
            controls=LoopControls(synthesis=False),
        )
        assert outcome.result.summary == NO_RESULT_PRODUCED

    def test_forced_synthesis_turns_a_budget_exhaustion_into_a_partial(self):
        turns = [_turn(_call("read_file", path="a")), _turn(content="here is what I found")]
        complete = Scripted(*turns)
        outcome = run(complete, _task(), executor=_reading_executor(), max_steps=2)
        assert outcome.result.summary == "here is what I found"
        assert complete.turns == 2  # one reading turn + the reserved synthesis turn

    def test_synthesis_never_runs_when_nothing_was_read(self):
        complete = Scripted(_turn(content=""))
        run(complete, _task(), executor=_reading_executor(), max_steps=1)
        assert complete.turns == 1

    def test_an_empty_finish_summary_is_synthesized(self):
        executor = FakeExecutor(
            read_file=ToolOutcome(result="contents"),
            finish=ToolOutcome(result="done", finished=True, finish_summary=""),
        )
        complete = Scripted(
            _turn(_call("read_file", path="a")),
            _turn(_call("finish")),
            _turn(content="the actual answer"),
        )
        outcome = run(complete, _task(), executor=executor, max_steps=5)
        assert outcome.result.summary == "the actual answer"

    def test_a_failing_synthesis_turn_degrades_rather_than_raising(self):
        complete = Scripted(_turn(_call("read_file", path="a")), RuntimeError("dead"))
        outcome = run(complete, _task(), executor=_reading_executor(), max_steps=2)
        assert outcome.exit_reason == EXIT_BUDGET
        assert any(d.code == "synthesis-failed" for d in outcome.degradations)

    def test_literal_finish_markup_is_recovered(self):
        content = (
            "<tool_call>\nfunction=finish>\n<parameter=summary>\n"
            "The whole report lives here.\n</parameter>\n</function>\n</tool_call>"
        )
        outcome = _drive(_turn(content=content), max_steps=3)
        assert outcome.exit_reason == EXIT_FINISHED
        assert outcome.result.summary == "The whole report lives here."
        assert outcome.result.finish_recovered == "literal-markup"

    def test_ordinary_prose_is_never_mistaken_for_a_finish(self):
        outcome = _drive(_turn(content="I will now read the file."), max_steps=3)
        assert outcome.exit_reason == EXIT_STOPPED
        assert outcome.result.finish_recovered is None

    def test_incompletion_is_flagged_on_a_no_deliverable_run(self):
        outcome = _drive(
            _turn(_call("read_file", path="a")),
            max_steps=1,
            controls=LoopControls(synthesis=False),
        )
        assert outcome.result.incompletion is not None
        assert outcome.result.incompletion.reason == "budget-exhausted"
        assert outcome.result.status == INCOMPLETE

    def test_a_clean_finish_carries_no_incompletion_record(self):
        outcome = _drive(_turn(_call("write_file", path="a.py"), _call("finish")))
        assert outcome.result.incompletion is None
        assert outcome.result.status == OK

    def test_incompletion_can_be_switched_off(self):
        outcome = _drive(
            _turn(_call("read_file", path="a")),
            max_steps=1,
            controls=LoopControls(synthesis=False, incompletion=False),
        )
        assert outcome.result.incompletion is None

    def test_a_read_intent_run_delivering_prose_is_complete(self):
        outcome = _drive(
            _turn(_call("read_file", path="a"), content="the findings"),
            max_steps=1,
            controls=LoopControls(synthesis=False, write_intent=False),
        )
        assert outcome.result.incompletion is None

    def test_zero_steps_is_its_own_incompletion_reason(self):
        outcome = _drive(_turn(content=""), max_steps=2, controls=LoopControls(synthesis=False))
        assert outcome.result.incompletion is not None
        assert outcome.result.incompletion.reason == "no-progress-zero-steps"

    def test_the_result_round_trips_through_json(self):
        from embodiment.contract import TaskResult

        outcome = _drive(_turn(_call("read_file", path="a"), _call("finish")))
        assert TaskResult.from_dict(outcome.result.to_dict()) == outcome.result


# ── 9. context windowing ──────────────────────────────────────────────────────


class TestContextWindowing:
    def test_no_budget_means_no_windowing(self):
        complete = Scripted(*[_turn(_call("read_file", path=f"f{i}")) for i in range(4)])
        run(complete, _task(), executor=_reading_executor(), max_steps=4)
        assert len(complete.calls[-1]) > len(complete.calls[0])

    def test_a_budget_trims_the_running_history(self):
        long_result = "x" * 4000
        executor = FakeExecutor(read_file=ToolOutcome(result=long_result))
        complete = Scripted(*[_turn(_call("read_file", path=f"f{i}")) for i in range(6)])
        run(
            complete,
            _task(),
            executor=executor,
            max_steps=6,
            controls=LoopControls(context_budget=500),
        )
        assert len(complete.calls[-1]) < 13

    def test_a_custom_token_counter_is_used(self):
        counted: list[int] = []

        def counter(messages: list[dict[str, Any]]) -> int:
            counted.append(len(messages))
            return len(messages)

        _drive(
            _turn(_call("finish")),
            controls=LoopControls(context_budget=100, count_tokens=counter),
        )
        assert counted


# ── 10. continuity seam (task t14's injection point) ──────────────────────────


class TestContinuitySeam:
    def test_the_three_boundaries_are_offered_in_order(self):
        seen: list[str] = []
        _drive(
            _turn(_call("read_file", path="a"), _call("finish")),
            continuity=lambda b: seen.append(b.name),
        )
        assert seen[0] == "before-action"
        assert seen[-1] == "before-memory"
        assert "before-completion" in seen

    def test_before_action_names_the_tool_about_to_run(self):
        seen: list[Boundary] = []
        _drive(_turn(_call("read_file", path="a")), max_steps=1, continuity=seen.append)
        action = [b for b in seen if b.name == "before-action"][0]
        assert action.tool == "read_file"
        assert action.arguments == {"path": "a"}

    def test_the_seam_cannot_alter_control_flow(self):
        executor = _reading_executor()
        _drive(
            _turn(_call("read_file", path="a"), _call("finish")),
            executor=executor,
            continuity=lambda b: "deny",  # a return value the loop must ignore
        )
        assert [name for name, _ in executor.seen] == ["read_file", "finish"]

    def test_a_raising_seam_degrades_and_never_aborts(self):
        def boom(boundary: Boundary) -> None:
            raise RuntimeError("eidetic down")

        outcome = _drive(_turn(_call("finish")), continuity=boom)
        assert outcome.exit_reason == EXIT_FINISHED
        assert any(d.code == "continuity-failed" for d in outcome.degradations)

    def test_no_seam_is_byte_identical(self):
        def build():
            return _turn(_call("read_file", path="a"), _call("finish"))

        assert _comparable(_drive(build())) == _comparable(
            _drive(build(), continuity=lambda b: None)
        )
