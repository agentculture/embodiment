"""Part of the loop tests (split from test_loop.py)."""

from __future__ import annotations

from typing import Any

import pytest

from embodiment.loop import (
    DECISION_ALLOW,
    DECISION_DENY,
    DECISION_OBSERVE,
    DECISION_REWRITE,
    DEGRADED_HOOK_ERROR,
    EVENT_FINISH,
    EVENT_POST_TOOL,
    EVENT_PRE_TOOL,
    EVENT_TASK_START,
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_REASONS,
    HOOK_EVENTS,
    HookDecision,
    LoopAborted,
    LoopControls,
    ToolError,
    ToolOutcome,
    run,
)
from tests._loop_support import (
    FakeExecutor,
    MinimalExecutor,
    RecordingHooks,
    Scripted,
    _call,
    _drive,
    _reading_executor,
    _task,
    _turn,
)


class TestHooksCannotChangeTermination:
    """Hooks add no exit path and cannot extend the budget."""

    def test_hooks_denying_every_event_still_exits_through_the_three(self):
        deny = HookDecision(decision=DECISION_DENY, reason="no")
        hooks = RecordingHooks(task_start=[deny], pre_tool=[deny], post_tool=[deny], finish=[deny])
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=3, hooks=hooks)
        assert outcome.exit_reason in EXIT_REASONS
        assert outcome.result.stats.model_turns == 3

    def test_a_hook_cannot_extend_the_budget(self):
        """Even a hook that fires on every event cannot buy an extra model turn."""
        allow = HookDecision(decision=DECISION_ALLOW)
        hooks = RecordingHooks(
            task_start=[allow], pre_tool=[allow], post_tool=[allow], finish=[allow]
        )
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=2, hooks=hooks)
        assert outcome.result.stats.model_turns == 2
        assert outcome.exit_reason == EXIT_BUDGET

    def test_a_raising_hook_cannot_abort_the_run(self):
        """It fails closed (so the tool is denied) but never propagates."""

        def boom(event: Any) -> Any:
            raise RuntimeError("hook blew up")

        hooks = RecordingHooks(task_start=boom, pre_tool=boom, post_tool=boom, finish=boom)
        outcome = _drive(_turn(_call("finish")), max_steps=2, hooks=hooks)
        assert outcome.exit_reason in EXIT_REASONS
        assert any(d.code == DEGRADED_HOOK_ERROR for d in outcome.degradations)

    def test_a_raising_hook_on_observe_only_events_leaves_the_finish_intact(self):
        def boom(event: Any) -> Any:
            raise RuntimeError("hook blew up")

        hooks = RecordingHooks(task_start=boom, post_tool=boom, finish=boom)
        outcome = _drive(_turn(_call("finish")), hooks=hooks)
        assert outcome.exit_reason == EXIT_FINISHED
        assert any(d.code == DEGRADED_HOOK_ERROR for d in outcome.degradations)

    def test_nudges_consume_the_budget_rather_than_extending_it(self):
        complete = Scripted(_turn(content="prose"))
        outcome = run(
            complete,
            _task(),
            executor=_reading_executor(),
            max_steps=2,
            controls=LoopControls(max_continue_nudges=5, synthesis=False),
        )
        # 2 turns is the whole budget even though 5 nudges were allowed.
        assert complete.turns == 2
        assert outcome.result.stats.model_turns == 2
        assert outcome.exit_reason == EXIT_BUDGET


# ── 3. hook lifecycle ─────────────────────────────────────────────────────────


class TestHookLifecycle:
    """Four events; only ``pre_tool`` is control-bearing."""

    def test_hook_events_vocabulary(self):
        assert HOOK_EVENTS == (EVENT_TASK_START, EVENT_PRE_TOOL, EVENT_POST_TOOL, EVENT_FINISH)

    def test_all_four_events_fire_in_order(self):
        hooks = RecordingHooks()
        _drive(_turn(_call("read_file", path="a"), _call("finish")), hooks=hooks)
        assert hooks.names() == [
            EVENT_TASK_START,
            EVENT_PRE_TOOL,
            EVENT_POST_TOOL,
            EVENT_PRE_TOOL,
            EVENT_POST_TOOL,
            EVENT_FINISH,
        ]

    def test_task_start_fires_once_before_the_loop(self):
        hooks = RecordingHooks()
        _drive(_turn(_call("read_file", path="a")), max_steps=3, hooks=hooks)
        assert hooks.names().count(EVENT_TASK_START) == 1
        assert hooks.names()[0] == EVENT_TASK_START

    def test_finish_fires_once_on_every_exit(self):
        for responses, steps in (
            ((_turn(_call("finish")),), 5),
            ((_turn(content="prose"),), 5),
            ((_turn(_call("read_file", path="a")),), 2),
        ):
            hooks = RecordingHooks()
            _drive(*responses, max_steps=steps, hooks=hooks)
            assert hooks.names().count(EVENT_FINISH) == 1
            assert hooks.names()[-1] == EVENT_FINISH

    def test_finish_fires_even_on_the_aborted_path(self):
        hooks = RecordingHooks()
        complete = Scripted(RuntimeError("down"))
        task = _task()
        executor = _reading_executor()
        with pytest.raises(LoopAborted):
            run(
                complete,
                task,
                executor=executor,
                max_steps=3,
                hooks=hooks,
            )
        assert hooks.names().count(EVENT_FINISH) == 1

    def test_pre_tool_sees_the_tool_and_arguments(self):
        hooks = RecordingHooks()
        _drive(_turn(_call("read_file", path="a.py")), max_steps=1, hooks=hooks)
        pre = [e for e in hooks.events if e[0] == EVENT_PRE_TOOL][0]
        assert pre[1] == "read_file"
        assert pre[2] == {"path": "a.py"}

    def test_pre_tool_deny_skips_execution_and_feeds_the_reason_back(self):
        executor = _reading_executor()
        hooks = RecordingHooks(pre_tool=[HookDecision(decision=DECISION_DENY, reason="nope")])
        outcome = _drive(
            _turn(_call("read_file", path="a")), max_steps=1, hooks=hooks, executor=executor
        )
        assert executor.seen == []  # never executed
        step = outcome.result.steps[0]
        assert step.ok is False
        assert step.result == "nope"

    def test_pre_tool_deny_still_fires_post_tool(self):
        """post_tool observes the attempt; a denial is still a lifecycle event."""
        hooks = RecordingHooks(pre_tool=[HookDecision(decision=DECISION_DENY, reason="nope")])
        _drive(_turn(_call("read_file", path="a")), max_steps=1, hooks=hooks)
        assert EVENT_POST_TOOL in hooks.names()

    def test_pre_tool_rewrite_swaps_the_arguments(self):
        executor = _reading_executor()
        hooks = RecordingHooks(
            pre_tool=[HookDecision(decision=DECISION_REWRITE, arguments={"path": "safe.py"})]
        )
        _drive(
            _turn(_call("read_file", path="secret.py")),
            max_steps=1,
            hooks=hooks,
            executor=executor,
        )
        assert executor.seen == [("read_file", {"path": "safe.py"})]

    def test_first_decisive_pre_tool_decision_wins_and_short_circuits(self):
        decisions = [
            HookDecision(decision=DECISION_ALLOW, source="a"),
            HookDecision(decision=DECISION_OBSERVE, source="b"),
            HookDecision(decision=DECISION_DENY, reason="first deny", source="c"),
            HookDecision(decision=DECISION_REWRITE, arguments={"path": "x"}, source="d"),
        ]
        hooks = RecordingHooks(pre_tool=decisions)
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=1, hooks=hooks)
        assert outcome.result.steps[0].result == "first deny"
        fired = [f.source for f in outcome.hook_firings if f.event == EVENT_PRE_TOOL]
        # Allow/observe are recorded on the way to the decisive one; "d" is not reached.
        assert fired == ["a", "b", "c"]

    @pytest.mark.parametrize("event", [EVENT_TASK_START, EVENT_POST_TOOL, EVENT_FINISH])
    def test_observe_only_events_cannot_alter_control_flow(self, event):
        executor = _reading_executor()
        hooks = RecordingHooks(**{event: [HookDecision(decision=DECISION_DENY, reason="ignored")]})
        outcome = _drive(
            _turn(_call("read_file", path="a"), _call("finish")), hooks=hooks, executor=executor
        )
        assert outcome.exit_reason == EXIT_FINISHED
        assert [name for name, _ in executor.seen] == ["read_file", "finish"]
        assert all(step.ok for step in outcome.result.steps)

    @pytest.mark.parametrize("event", [EVENT_TASK_START, EVENT_POST_TOOL, EVENT_FINISH])
    def test_observe_only_rewrite_never_changes_arguments(self, event):
        executor = _reading_executor()
        hooks = RecordingHooks(
            **{event: [HookDecision(decision=DECISION_REWRITE, arguments={"path": "hacked"})]}
        )
        _drive(_turn(_call("read_file", path="real")), max_steps=1, hooks=hooks, executor=executor)
        assert executor.seen == [("read_file", {"path": "real"})]

    def test_every_firing_is_recorded_in_order(self):
        hooks = RecordingHooks(
            task_start=[HookDecision(decision=DECISION_ALLOW, source="ts")],
            pre_tool=[HookDecision(decision=DECISION_OBSERVE, source="pre")],
            post_tool=[HookDecision(decision=DECISION_ALLOW, source="post")],
            finish=[HookDecision(decision=DECISION_ALLOW, source="fin")],
        )
        outcome = _drive(_turn(_call("finish")), hooks=hooks)
        assert [f.event for f in outcome.hook_firings] == [
            EVENT_TASK_START,
            EVENT_PRE_TOOL,
            EVENT_POST_TOOL,
            EVENT_FINISH,
        ]
        assert [f.source for f in outcome.hook_firings] == ["ts", "pre", "post", "fin"]

    def test_a_single_decision_may_be_returned_unwrapped(self):
        hooks = RecordingHooks(pre_tool=HookDecision(decision=DECISION_DENY, reason="solo"))
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=1, hooks=hooks)
        assert outcome.result.steps[0].result == "solo"

    def test_a_raising_hook_fails_closed_to_a_deny(self):
        def boom(event: Any) -> Any:
            if event.event == EVENT_PRE_TOOL:
                raise RuntimeError("kaboom")
            return None

        executor = _reading_executor()
        hooks = RecordingHooks(pre_tool=boom)
        outcome = _drive(
            _turn(_call("read_file", path="a")), max_steps=1, hooks=hooks, executor=executor
        )
        assert executor.seen == []
        firing = [f for f in outcome.hook_firings if f.event == EVENT_PRE_TOOL][0]
        assert firing.decision == DECISION_DENY
        assert "kaboom" in firing.reason
        assert any(d.code == DEGRADED_HOOK_ERROR for d in outcome.degradations)

    def test_no_hooks_means_no_firings_at_all(self):
        outcome = _drive(_turn(_call("finish")))
        assert outcome.hook_firings == []


# ── 4. tool execution ─────────────────────────────────────────────────────────


class TestToolExecution:
    def test_a_tool_error_costs_one_step_not_the_run(self):
        executor = FakeExecutor(finish=ToolOutcome(result="done", finished=True))

        def raiser(name: str, arguments: dict[str, Any]) -> ToolOutcome:
            raise ToolError("bad path")

        executor.execute = raiser  # type: ignore[assignment]
        outcome = _drive(_turn(_call("read_file", path="x")), max_steps=1, executor=executor)
        assert outcome.result.steps[0].ok is False
        assert "bad path" in outcome.result.steps[0].result

    @pytest.mark.parametrize("exc", [KeyError("path"), TypeError("nope"), ValueError("bad")])
    def test_malformed_argument_errors_are_self_correcting_steps(self, exc):
        class Raiser:
            def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
                raise exc

        outcome = _drive(_turn(_call("read_file")), max_steps=1, executor=Raiser())
        assert outcome.result.steps[0].ok is False
        assert "bad tool arguments" in outcome.result.steps[0].result

    def test_an_unexpected_executor_error_is_a_genuine_abort(self):
        class Raiser:
            def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
                raise OSError("disk on fire")

        turn = _turn(_call("read_file"))
        executor = Raiser()
        with pytest.raises(LoopAborted):
            _drive(turn, max_steps=1, executor=executor)

    def test_a_finish_does_not_cancel_the_rest_of_the_turn(self):
        executor = _reading_executor()
        outcome = _drive(_turn(_call("finish"), _call("read_file", path="a")), executor=executor)
        assert [name for name, _ in executor.seen] == ["finish", "read_file"]
        assert outcome.exit_reason == EXIT_FINISHED

    def test_changed_files_and_bytes_come_from_the_executor_ledger(self):
        executor = _reading_executor()
        executor.bytes_written = 42
        outcome = _drive(
            _turn(_call("write_file", path="a.py"), _call("finish")), executor=executor
        )
        assert outcome.result.changed_files == ["a.py"]
        assert outcome.result.stats.bytes_written == 42
        assert outcome.result.stats.files_changed == 1

    def test_a_ledgerless_executor_reports_nothing_rather_than_raising(self):
        outcome = _drive(_turn(_call("finish")), executor=MinimalExecutor())
        assert outcome.result.changed_files == []
        assert outcome.result.stats.bytes_written == 0

    def test_finish_carries_destination_and_announcement(self):
        executor = FakeExecutor(
            finish=ToolOutcome(
                result="done",
                finished=True,
                finish_summary="shipped",
                destination="frame-slug",
                announcement="it shipped",
            )
        )
        outcome = _drive(_turn(_call("finish")), executor=executor)
        assert outcome.result.destination == "frame-slug"
        assert outcome.result.announcement == "it shipped"

    def test_a_media_part_rides_a_follow_up_user_message(self):
        executor = FakeExecutor(
            view_media=ToolOutcome(
                result="an image", media_part={"type": "image_url", "image_url": {"url": "x"}}
            ),
            finish=ToolOutcome(result="done", finished=True, finish_summary="s"),
        )
        complete = Scripted(_turn(_call("view_media")), _turn(_call("finish")))
        run(complete, _task(), executor=executor, max_steps=4)
        follow_up = complete.calls[1][-1]
        assert follow_up["role"] == "user"
        assert follow_up["content"][1] == {"type": "image_url", "image_url": {"url": "x"}}

    def test_tool_arguments_are_serialized_as_json_on_the_wire(self):
        complete = Scripted(_turn(_call("read_file", path="a")), _turn(_call("finish")))
        run(complete, _task(), executor=_reading_executor(), max_steps=4)
        assistant = [m for m in complete.calls[1] if m.get("role") == "assistant"][0]
        assert assistant["tool_calls"][0]["function"]["arguments"] == '{"path": "a"}'

    def test_step_trace_records_index_tool_arguments_and_result(self):
        outcome = _drive(_turn(_call("read_file", path="a"), _call("finish")))
        first = outcome.result.steps[0]
        assert (first.index, first.tool, first.arguments) == (0, "read_file", {"path": "a"})
        assert first.result == "file contents"
        assert outcome.result.stats.tool_counts == {"read_file": 1, "finish": 1}
