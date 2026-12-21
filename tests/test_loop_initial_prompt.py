"""Part of the loop tests (split from test_loop.py)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ERROR, ContextPacket, ModelResponse
from embodiment.loop import (
    DECISION_DENY,
    DEGRADED_CONTEXT_OVERFLOW,
    DEGRADED_MEDIA_REJECTED,
    DEGRADED_OBSERVER,
    DEGRADED_OVERFLOW_EXHAUSTED,
    DEGRADED_PRESENCE,
    DEGRADED_PROGRESS,
    EXIT_FINISHED,
    HookDecision,
    LoopAborted,
    LoopControls,
    run,
)
from tests._loop_support import (
    FakeSink,
    RecordingHooks,
    Scripted,
    _call,
    _comparable,
    _drive,
    _reading_executor,
    _task,
    _turn,
)

# ── 5. the initial prompt ─────────────────────────────────────────────────────


class TestInitialPrompt:
    def test_instruction_context_constraints_goal_and_acceptance(self):
        complete = Scripted(_turn(_call("finish")))
        task = _task(
            context="some context",
            constraints=["be brief"],
            goal="ship it",
            acceptance=["tests pass"],
        )
        run(complete, task, executor=_reading_executor(), max_steps=2)
        user = complete.calls[0][1]["content"]
        assert "do the thing" in user
        assert "some context" in user
        assert "- be brief" in user
        assert "ship it" in user
        assert "- tests pass" in user

    def test_no_attachments_keeps_the_first_turn_a_plain_string(self):
        complete = Scripted(_turn(_call("finish")))
        run(complete, _task(), executor=_reading_executor(), max_steps=2)
        assert isinstance(complete.calls[0][1]["content"], str)

    def test_an_unreadable_attachment_degrades_to_a_placeholder(self):
        complete = Scripted(_turn(_call("finish")))
        task = _task(attachments=[{"path": "/nope/missing.png", "media_type": "image/png"}])
        outcome = run(complete, task, executor=_reading_executor(), max_steps=2)
        parts = complete.calls[0][1]["content"]
        assert parts[0]["type"] == "text"
        assert "unreadable" in parts[1]["text"]
        assert any(d.code == "attachment-unreadable" for d in outcome.degradations)

    def test_the_system_prompt_is_the_hosts_to_supply(self):
        complete = Scripted(_turn(_call("finish")))
        run(complete, _task(), executor=_reading_executor(), max_steps=2, system_prompt="be Gwen")
        assert complete.calls[0][0] == {"role": "system", "content": "be Gwen"}

    def test_a_default_system_prompt_names_no_tool_surface(self):
        """C6: the loop must not assume a shell/file tool surface exists."""
        complete = Scripted(_turn(_call("finish")))
        run(complete, _task(), executor=_reading_executor(), max_steps=2)
        system = complete.calls[0][0]["content"]
        for token in ("run_command", "write_file", "edit_file", "shell"):
            assert token not in system


# ── 6. presence binding ───────────────────────────────────────────────────────


class TestPresenceBinding:
    def test_acknowledge_is_called_once_before_the_first_step(self):
        sink = FakeSink()
        packet = ContextPacket(original="do the thing")
        _drive(
            _turn(_call("read_file", path="a"), _call("finish")),
            task=_task(context_packet=packet),
            presence=sink,
        )
        assert sink.acknowledged == [packet]

    def test_acknowledge_precedes_every_progress_boundary(self):
        order: list[str] = []

        class Ordered(FakeSink):
            def acknowledge(self, packet):
                order.append("ack")
                return super().acknowledge(packet)

            def on_progress_boundary(self, **kw):
                order.append("boundary")
                return super().on_progress_boundary(**kw)

        _drive(_turn(_call("read_file", path="a"), _call("finish")), presence=Ordered())
        assert order[0] == "ack"
        assert order.count("ack") == 1

    def test_one_progress_boundary_per_step(self):
        sink = FakeSink()
        _drive(
            _turn(_call("read_file", path="a"), _call("read_file", path="b"), _call("finish")),
            presence=sink,
        )
        steps = [b for b in sink.boundaries if not b[1]]
        assert len(steps) == 3
        assert [s[0] for s in steps] == [1, 2, 3]

    def test_a_denied_step_still_reports_a_boundary(self):
        sink = FakeSink()
        hooks = RecordingHooks(pre_tool=[HookDecision(decision=DECISION_DENY, reason="no")])
        _drive(_turn(_call("read_file", path="a")), max_steps=1, presence=sink, hooks=hooks)
        assert [b for b in sink.boundaries if not b[1]] == [(1, False)]

    def test_operator_messages_are_routed_to_the_sink(self):
        sink = FakeSink()
        inbox = [["are you there?"], [], ["still working?"]]

        def poll() -> list[str]:
            return inbox.pop(0) if inbox else []

        _drive(_turn(_call("read_file", path="a")), max_steps=4, presence=sink, operator_inbox=poll)
        assert sink.operator == ["are you there?", "still working?"]

    def test_no_inbox_means_no_operator_routing(self):
        sink = FakeSink()
        _drive(_turn(_call("finish")), presence=sink)
        assert sink.operator == []

    def test_no_sink_and_an_inactive_sink_are_byte_identical(self):
        def build():
            return _turn(_call("read_file", path="a"), _call("finish"))

        bare = _drive(build())
        inactive = _drive(build(), presence=FakeSink(active=False))
        assert _comparable(bare) == _comparable(inactive)

    def test_an_active_sink_changes_nothing_the_host_can_observe(self):
        def build():
            return _turn(_call("read_file", path="a"), _call("finish"))

        bare = _drive(build())
        attended = _drive(build(), presence=FakeSink())
        assert _comparable(bare) == _comparable(attended)

    def test_an_inactive_sink_is_never_called(self):
        sink = FakeSink(active=False)
        _drive(_turn(_call("read_file", path="a"), _call("finish")), presence=sink)
        assert (sink.acknowledged, sink.boundaries, sink.operator) == ([], [], [])

    def test_a_raising_sink_degrades_and_never_aborts(self):
        sink = FakeSink(raises=True)
        outcome = _drive(_turn(_call("read_file", path="a"), _call("finish")), presence=sink)
        assert outcome.exit_reason == EXIT_FINISHED
        assert any(d.code == DEGRADED_PRESENCE for d in outcome.degradations)

    def test_the_real_presence_engine_satisfies_the_binding(self):
        from embodiment.presence import UpdateCadence
        from embodiment.presence_engine import PresenceEngine, PresenceIO

        spoken: list[str] = []
        engine = PresenceEngine(
            io=PresenceIO(render=spoken.append),
            cadence=UpdateCadence(every_steps=1, max_updates=10),
        )
        outcome = _drive(
            _turn(_call("read_file", path="a"), _call("finish")),
            task=_task(context_packet=ContextPacket(original="do the thing", ack="on it")),
            presence=engine,
        )
        assert outcome.exit_reason == EXIT_FINISHED
        assert spoken  # the pump actually spoke through the injected IO


# ── 7. degradation is observable (C3) ─────────────────────────────────────────


class TestDegradationIsObservable:
    def test_context_overflow_shrinks_and_retries(self):
        attempts: list[int] = []

        def flaky(messages: list[dict[str, Any]]) -> ModelResponse:
            attempts.append(len(messages))
            if len(attempts) == 1:
                raise RuntimeError("This model's maximum context length is 4096 tokens")
            return _turn(_call("finish"))

        outcome = _drive(flaky, controls=LoopControls(context_budget=200))
        assert outcome.exit_reason == EXIT_FINISHED
        assert len(attempts) == 2
        codes = [d.code for d in outcome.degradations]
        assert DEGRADED_CONTEXT_OVERFLOW in codes

    def test_an_exhausted_overflow_preserves_the_partial_and_records_it(self):
        overflow = RuntimeError("maximum context length exceeded")
        controls = LoopControls(context_budget=50, max_overflow_retries=2)
        with pytest.raises(LoopAborted) as excinfo:
            _drive(overflow, controls=controls)
        codes = [d.code for d in excinfo.value.outcome.degradations]
        assert DEGRADED_OVERFLOW_EXHAUSTED in codes
        assert excinfo.value.result.status == ERROR

    def test_overflow_retries_are_bounded(self):
        calls: list[int] = []

        def always_overflow(messages: list[dict[str, Any]]) -> ModelResponse:
            calls.append(1)
            raise RuntimeError("maximum context length is 4096 tokens")

        controls = LoopControls(context_budget=4000, max_overflow_retries=2)
        with pytest.raises(LoopAborted):
            _drive(always_overflow, controls=controls)
        assert len(calls) <= 3  # first attempt + at most two retries

    def test_a_non_degradable_error_is_never_retried(self):
        calls: list[int] = []

        def boom(messages: list[dict[str, Any]]) -> ModelResponse:
            calls.append(1)
            raise RuntimeError("something else entirely")

        controls = LoopControls(context_budget=4000)
        with pytest.raises(LoopAborted):
            _drive(boom, controls=controls)
        assert len(calls) == 1

    def test_media_rejection_flattens_and_retries_text_only(self):
        attempts: list[Any] = []

        def refusing(messages: list[dict[str, Any]]) -> ModelResponse:
            attempts.append(messages[1]["content"])
            if len(attempts) == 1:
                raise RuntimeError("HTTP 400: At most 0 image(s) may be provided in one prompt")
            return _turn(_call("finish"))

        png = Path(__file__).resolve().parents[1] / "tests" / "_fixture.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        try:
            task = _task(attachments=[{"path": str(png), "media_type": "image/png"}])
            outcome = run(refusing, task, executor=_reading_executor(), max_steps=4)
        finally:
            png.unlink()
        assert len(attempts) == 2
        assert isinstance(attempts[1], str)  # flattened
        assert any(d.code == DEGRADED_MEDIA_REJECTED for d in outcome.degradations)
        assert outcome.result.media == {"attachments": [{"path": str(png), "status": "dropped"}]}

    def test_a_raising_progress_sink_is_recorded_not_fatal(self):
        def boom(*args: Any) -> None:
            raise RuntimeError("sink down")

        outcome = _drive(_turn(_call("finish")), progress=boom)
        assert outcome.exit_reason == EXIT_FINISHED
        assert any(d.code == DEGRADED_PROGRESS for d in outcome.degradations)

    def test_a_raising_observer_is_recorded_once_then_left_alone(self):
        seen: list[Any] = []

        def boom(event: Any) -> None:
            seen.append(event)
            raise RuntimeError("observer down")

        outcome = _drive(_turn(_call("read_file", path="a"), _call("finish")), observer=boom)
        assert outcome.exit_reason == EXIT_FINISHED
        assert len(seen) == 1  # disabled after the first failure
        assert [d.code for d in outcome.degradations].count(DEGRADED_OBSERVER) == 1

    def test_every_degradation_reaches_the_observer(self):
        events: list[Any] = []
        hooks = RecordingHooks(pre_tool=lambda e: (_ for _ in ()).throw(RuntimeError("no")))
        outcome = _drive(
            _turn(_call("read_file", path="a")), max_steps=1, hooks=hooks, observer=events.append
        )
        degradations = [e for e in events if e.kind == "degradation"]
        assert len(degradations) == len(outcome.degradations)

    def test_progress_receives_raw_arguments_not_a_rendered_label(self):
        seen: list[tuple[Any, ...]] = []
        _drive(
            _turn(_call("read_file", path="a"), _call("finish")), progress=lambda *a: seen.append(a)
        )
        steps = [s for s in seen if s[1]]
        assert steps[0] == (0, "read_file", {"path": "a"}, True)

    def test_a_phase_notice_uses_the_empty_tool_sentinel(self):
        seen: list[tuple[Any, ...]] = []
        _drive(_turn(_call("finish")), progress=lambda *a: seen.append(a))
        phases = [s for s in seen if s[1] == ""]
        assert phases
        assert isinstance(phases[0][2], str)
