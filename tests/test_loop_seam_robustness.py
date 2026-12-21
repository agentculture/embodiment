"""Part of the loop tests (split from test_loop.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import OK
from embodiment.loop import (
    DECISION_DENY,
    DEGRADED_MEDIA_REJECTED,
    DEGRADED_PRESENCE,
    DEGRADED_PROGRESS,
    DEGRADED_TOOL_ARGUMENTS,
    EVENT_PRE_TOOL,
    EXIT_ABORTED,
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_STOPPED,
    HookDecision,
    LoopAborted,
    LoopControls,
    ToolOutcome,
    run,
)
from tests._loop_support import (
    FakeExecutor,
    FakeSink,
    RecordingHooks,
    Scripted,
    _boom_sink,
    _call,
    _drive,
    _never_finishes,
    _reading_executor,
    _task,
    _turn,
    _work_ctx,
)

# ── 11. seam robustness (the C3 claims, exercised) ────────────────────────────


class TestSeamRobustness:
    """Every "never raises into the host" claim above, driven at least once."""

    def test_hook_event_payload_is_json_ready(self):
        from embodiment.loop import HookEvent

        payload = HookEvent(
            event=EVENT_PRE_TOOL, task=_task(), tool="read_file", arguments={"path": "a"}
        ).payload()
        assert json.loads(json.dumps(payload))["tool"] == "read_file"
        assert payload["task_id"] == "t1"
        assert payload["repo_path"] == "/repo"

    def test_firing_and_degradation_records_serialize(self):
        hooks = RecordingHooks(pre_tool=[HookDecision(decision=DECISION_DENY, reason="no")])
        outcome = _drive(
            _turn(_call("read_file", path="a")), max_steps=1, hooks=hooks, progress=_boom_sink
        )
        assert outcome.hook_firings[0].to_dict()["decision"] == DECISION_DENY
        assert outcome.degradations[0].to_dict()["code"] == DEGRADED_PROGRESS

    @pytest.mark.parametrize("reply", ["deny", b"deny", {"decision": "deny"}, 7, object()])
    def test_a_junk_hook_reply_is_ignored_rather_than_trusted(self, reply):
        executor = _reading_executor()
        hooks = RecordingHooks(pre_tool=reply)
        _drive(_turn(_call("read_file", path="a")), max_steps=1, hooks=hooks, executor=executor)
        assert executor.seen == [("read_file", {"path": "a"})]

    def test_non_decision_items_in_a_sequence_are_dropped(self):
        hooks = RecordingHooks(
            pre_tool=["junk", HookDecision(decision=DECISION_DENY, reason="real", source="s")]
        )
        outcome = _drive(_turn(_call("read_file", path="a")), max_steps=1, hooks=hooks)
        assert [f.source for f in outcome.hook_firings] == ["s"]

    def test_a_sink_whose_active_probe_raises_disarms_the_lane(self):
        class Hostile(FakeSink):
            @property
            def active(self) -> bool:
                raise RuntimeError("no idea")

        sink = Hostile()
        outcome = _drive(_turn(_call("finish")), presence=sink)
        assert outcome.exit_reason == EXIT_FINISHED
        assert sink.acknowledged == []
        assert any(d.code == DEGRADED_PRESENCE for d in outcome.degradations)

    def test_a_raising_operator_inbox_degrades(self):
        def poll():
            raise RuntimeError("mic down")

        outcome = _drive(_turn(_call("finish")), presence=FakeSink(), operator_inbox=poll)
        assert outcome.exit_reason == EXIT_FINISHED
        assert any("operator inbox" in d.reason for d in outcome.degradations)

    def test_a_sink_that_chokes_on_an_operator_message_degrades(self):
        class Choker(FakeSink):
            def on_operator_message(self, text: str):
                raise RuntimeError("lost the thread")

        sink = Choker()
        outcome = _drive(_turn(_call("finish")), presence=sink, operator_inbox=lambda: ["hello?"])
        assert outcome.exit_reason == EXIT_FINISHED
        assert any(d.code == DEGRADED_PRESENCE for d in outcome.degradations)

    def test_an_inbox_without_a_sink_still_drains(self):
        drained: list[int] = []

        def poll():
            drained.append(1)
            return ["hello"]

        events: list[Any] = []
        _drive(_turn(_call("finish")), operator_inbox=poll, observer=events.append)
        assert drained
        assert any(e.kind == "operator" for e in events)

    def test_string_arguments_pass_through_to_the_wire_unchanged(self):
        from embodiment.loop import _arguments_json

        ctx = _work_ctx()
        assert _arguments_json(ctx, "read_file", '{"path": "a"}') == '{"path": "a"}'
        assert _arguments_json(ctx, "read_file", {"path": "a"}) == '{"path": "a"}'
        assert ctx.degradations == []

    def test_unserializable_tool_call_arguments_are_coerced_to_valid_json_and_degrade(self):
        """``ToolCall.arguments`` is typed ``dict[str, Any]``: nothing upstream
        constrains its VALUES to JSON primitives, so a seam is free to hand back
        a bare ``Path``. ``json.dumps`` would raise ``TypeError`` on it; the loop
        must coerce and record, never abort (constraint C3)."""
        from embodiment.loop import _arguments_json

        ctx = _work_ctx()
        result = _arguments_json(ctx, "read_file", {"path": Path("/nope/missing")})
        parsed = json.loads(result)  # still valid, replayable JSON
        assert parsed["path"] == str(Path("/nope/missing"))
        assert [d.code for d in ctx.degradations] == [DEGRADED_TOOL_ARGUMENTS]
        assert "read_file" in ctx.degradations[0].reason

    def test_a_tool_call_argument_hostile_to_both_json_and_str_never_raises(self):
        """The ``default=str`` fallback itself calls arbitrary ``__str__`` — an
        adversarial value can make THAT raise too. The last-resort branch names
        only the tool and the value's type, a call that cannot itself fail."""
        from embodiment.loop import _arguments_json

        class Hostile:
            def __str__(self) -> str:  # pragma: no cover - exercised via json.dumps
                raise RuntimeError("even str() refuses")

        ctx = _work_ctx()
        result = _arguments_json(ctx, "read_file", {"weird": Hostile()})
        parsed = json.loads(result)
        assert "_unserializable_arguments" in parsed
        assert "read_file" in parsed["_unserializable_arguments"]
        assert [d.code for d in ctx.degradations] == [DEGRADED_TOOL_ARGUMENTS]

    def test_a_drive_with_unserializable_tool_call_arguments_still_finishes(self):
        """End to end: a seam that hands back a non-JSON-serializable argument
        value must not abort the drive — the assistant turn replays with the
        value coerced to a string, and the loop reaches its normal finish."""
        complete = Scripted(
            _turn(_call("read_file", path=Path("/nope"))),
            _turn(_call("finish")),
        )
        outcome = run(complete, _task(), executor=_reading_executor(), max_steps=4)
        assert outcome.exit_reason == EXIT_FINISHED
        replayed = complete.calls[1]
        assistant = next(m for m in replayed if m["role"] == "assistant")
        parsed = json.loads(assistant["tool_calls"][0]["function"]["arguments"])
        assert parsed["path"] == str(Path("/nope"))
        assert any(d.code == DEGRADED_TOOL_ARGUMENTS for d in outcome.degradations)

    @pytest.mark.parametrize(
        "content",
        [
            "function=finish> but no parameter block",
            "function=finish><parameter=summary>unterminated",
            "function=finish><parameter=summary>   </parameter>",
        ],
    )
    def test_incomplete_finish_markup_is_not_a_finish(self, content):
        outcome = _drive(_turn(content=content), max_steps=3)
        assert outcome.exit_reason == EXIT_STOPPED

    def test_the_window_floor_is_recorded_and_gives_up(self):
        overflow = RuntimeError("maximum context length exceeded")
        controls = LoopControls(context_budget=1, max_overflow_retries=5)
        with pytest.raises(LoopAborted) as excinfo:
            _drive(overflow, controls=controls)
        reasons = [d.reason for d in excinfo.value.outcome.degradations]
        assert any("floor" in r for r in reasons)

    def test_a_media_refusal_with_nothing_to_flatten_is_not_retried(self):
        refusal = RuntimeError("HTTP 400: At most 0 image(s) may be provided")
        with pytest.raises(LoopAborted) as excinfo:
            _drive(refusal)
        assert not [
            d for d in excinfo.value.outcome.degradations if d.code == DEGRADED_MEDIA_REJECTED
        ]

    def test_an_unreadable_bytes_written_ledger_degrades(self):
        executor = _reading_executor()
        executor.bytes_written = "not a number"  # type: ignore[assignment]
        outcome = _drive(_turn(_call("finish")), executor=executor)
        assert outcome.result.stats.bytes_written == 0
        assert any("bytes_written" in d.reason for d in outcome.degradations)

    def test_an_unreadable_changed_ledger_degrades(self):
        executor = _reading_executor()
        executor.changed = 7  # type: ignore[assignment]
        outcome = _drive(_turn(_call("finish")), executor=executor)
        assert outcome.result.changed_files == []
        assert any("changed" in d.reason for d in outcome.degradations)

    def test_sub_results_are_snapshotted_when_the_executor_keeps_them(self):
        from embodiment.contract import SubResult

        child = SubResult(task_id="c1", engine="mock", model="m", status=OK, summary="did it")
        executor = _reading_executor()
        executor.sub_results = [child]  # type: ignore[attr-defined]
        outcome = _drive(_turn(_call("finish")), executor=executor)
        assert outcome.result.sub_results == [child]

    def test_a_meta_finish_with_no_changes_is_write_no_changes(self):
        executor = FakeExecutor(
            read_file=ToolOutcome(result="contents"),
            finish=ToolOutcome(
                result="done", finished=True, finish_summary="I will implement this next."
            ),
        )
        outcome = _drive(_turn(_call("read_file", path="a"), _call("finish")), executor=executor)
        assert outcome.result.incompletion is not None
        assert outcome.result.incompletion.reason == "write-no-changes"

    def test_a_read_intent_stop_with_no_prose_is_an_empty_deliverable(self):
        complete = Scripted(_turn(_call("read_file", path="a")), _turn(), _turn())
        outcome = run(
            complete,
            _task(),
            executor=_reading_executor(),
            max_steps=4,
            controls=LoopControls(synthesis=False, write_intent=False),
        )
        assert outcome.exit_reason == EXIT_STOPPED
        assert outcome.result.incompletion is not None
        assert outcome.result.incompletion.reason == "empty-deliverable"


class TestAbortIsReportedHonestly:
    """An abort must not masquerade as a budget exhaustion.

    Found by an independent review (`ask-colleague review`) of this branch:
    `outcome` defaulted to EXIT_BUDGET before the try, so a seam raising three
    steps into a twenty-step drive reported exit_reason="budget" — the loop
    claiming it had spent a budget it had barely touched.
    """

    def test_a_raising_seam_reports_aborted_not_budget(self):
        def explode(_messages):
            raise RuntimeError("the endpoint died")

        task = _task()
        executor = FakeExecutor()
        with pytest.raises(LoopAborted) as caught:
            run(explode, task, executor=executor, max_steps=20)
        assert caught.value.outcome.exit_reason == EXIT_ABORTED
        assert caught.value.outcome.exit_reason != EXIT_BUDGET

    def test_a_genuine_budget_exit_still_says_budget(self):
        """The fix must not make every partial look like an abort."""
        outcome = run(_never_finishes, _task(), executor=FakeExecutor(), max_steps=2)
        assert outcome.exit_reason == EXIT_BUDGET

    def test_the_partial_work_still_survives_an_abort(self):
        calls = iter([_turn(_call("noop")), _turn(_call("noop"))])

        def one_then_die(_messages):
            try:
                return next(calls)
            except StopIteration:
                raise RuntimeError("died mid-drive") from None

        task = _task()
        executor = FakeExecutor()
        with pytest.raises(LoopAborted) as caught:
            run(one_then_die, task, executor=executor, max_steps=20)
        assert caught.value.outcome.result.steps, "partial work was lost"
