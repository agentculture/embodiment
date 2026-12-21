"""Part of the presence_engine tests (split from test_presence_engine.py)."""

from __future__ import annotations

import ast
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.loop import (
    DEGRADED_PRESENCE,
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_REASONS,
    EXIT_STOPPED,
    LoopAborted,
)
from embodiment.presence import UpdateCadence
from embodiment.presence_engine import BOUNDARY_SYNTHESIS, PresenceEngine
from tests._loop_sources import LoopSources
from tests._presence_engine_support import _ThreeBeatSink
from tests._presence_engine_support_exit import (
    _drive_to,
    _ExitHost,
    _OrderedLaggingMuse,
    _terminal_drains,
)


class TestTheTerminalBeatFiresOnEveryExit:
    """Issue #23 (deviation ``d3``): the drain must not depend on the exit.

    t4 hung the terminal beat on the forced-synthesis phase notice, which fires
    only when ``_maybe_force_synthesis`` actually runs a turn. A drive that
    finished cleanly with a summary skipped it entirely, so the fix did not fire
    on the workload that measured the loss — and c22's honesty condition ("zero
    muse sessions started on the terminal boundary") could be satisfied
    vacuously, by there being no terminal boundary at all.
    """

    def test_a_clean_finish_fires_exactly_one_terminal_drain(self):
        """THE regression: this was zero before, on the measured workload."""
        host, muse, engine, outcome = _drive_to(EXIT_FINISHED)
        assert outcome.result.summary == _ExitHost.SUMMARY
        # No synthesis turn: two completions, both from the work loop. Nothing
        # after the loop would have announced a phase to ride.
        assert len(host.messages_at_turn) == 2
        assert host.order.count("complete") == 2
        assert _terminal_drains(engine) == 1
        assert BOUNDARY_SYNTHESIS not in [b.kind for b in muse.considered]

    def test_a_stopped_drive_fires_exactly_one_terminal_drain(self):
        _, muse, engine, _ = _drive_to(EXIT_STOPPED)
        assert _terminal_drains(engine) == 1
        assert BOUNDARY_SYNTHESIS not in [b.kind for b in muse.considered]

    def test_a_budget_drive_fires_exactly_one_and_never_two(self):
        """The double-fire guard: budget already had a beat via the phase notice."""
        _, _, engine, _ = _drive_to(EXIT_BUDGET)
        assert _terminal_drains(engine) == 1

    def test_every_exit_reason_is_covered_by_one_of_the_three_cases(self):
        """No exit slips through: the set asserted above IS the loop's set."""
        assert set(EXIT_REASONS) == {EXIT_FINISHED, EXIT_STOPPED, EXIT_BUDGET}

    def test_the_clean_finish_counsel_is_delivered_instead_of_stranded(self):
        """It reaches the operator and the record — the drop it replaces did not."""
        host, muse, engine, _ = _drive_to(EXIT_FINISHED)
        last = muse.considered[-1]
        last_counsel = f"counsel on {last.kind}@{last.step_count}"
        assert host.guided[-1] == last_counsel
        assert engine.snapshot()["injections"][-1]["text"] == last_counsel

    def test_clean_finish_counsel_reaches_no_further_cortex_turn(self):
        """Said plainly, because the alternative is overclaiming.

        A clean finish has no turn left by construction: the drive is over and
        nothing follows the terminal beat. The counsel lands in the running
        message list (so a continued drive carries it) and in the durable
        record, but no completion in THIS drive ever saw it. The exits that
        force a synthesis turn are the ones where counsel still reaches the
        cortex — which is why the drain is placed before that turn, not after.
        """
        host, muse, _, _ = _drive_to(EXIT_FINISHED)
        last_counsel = f"counsel on {muse.considered[-1].kind}@{muse.considered[-1].step_count}"
        assert last_counsel in [str(m.get("content", "")) for m in (host.live or [])]
        assert all(
            last_counsel not in [str(m.get("content", "")) for m in turn]
            for turn in host.messages_at_turn
        )

    def test_stopped_drive_counsel_still_reaches_the_synthesis_turn(self):
        """The placement guarantee, on an exit that never had a beat before."""
        host, muse, _, outcome = _drive_to(EXIT_STOPPED)
        assert len(host.messages_at_turn) == 3  # two reading turns, then synthesis
        last_counsel = f"counsel on {muse.considered[-1].kind}@{muse.considered[-1].step_count}"
        assert last_counsel in [str(m.get("content", "")) for m in host.last_turn()]
        assert outcome.result.summary  # the synthesis turn answered

    def test_the_drain_precedes_the_completion_boundary_and_the_synthesis_turn(self):
        """Placement, asserted as an ORDER rather than a line number.

        Drive end is the single trigger, and it fires *before* the continuity
        completion boundary and before the forced synthesis turn — the two
        consumers left after the work loop exits. Fired after either one, the
        counsel could only reach the durable record.
        """
        host, _, _, _ = _drive_to(EXIT_BUDGET)
        tail = host.order[host.order.index("before-completion") - 1 :]
        assert tail == ["drain", "before-completion", "complete", "before-memory"]

    def test_the_aborted_path_fires_no_terminal_beat(self):
        """A raising seam is not an exit reason, and gets no last beat.

        Recorded as a decision rather than an oversight: the drive is raising,
        there is no synthesis turn and no durable write, so a terminal beat
        there would deliver counsel into a host already handling an exception.
        """
        host = _ExitHost(EXIT_FINISHED)
        muse = _OrderedLaggingMuse(host.order)
        engine = PresenceEngine(io=host.io(), muse=muse, cadence=UpdateCadence(every_steps=1))

        def boom(_messages: list[dict[str, Any]]) -> ModelResponse:
            raise RuntimeError("engine down")

        host.complete = boom  # type: ignore[method-assign]
        with pytest.raises(LoopAborted):
            host.drive(engine)
        assert _terminal_drains(engine) == 0

    def test_a_three_beat_sink_sees_no_new_beat_on_a_clean_finish(self):
        """Byte-compatibility, restated for the widened trigger.

        The drive-end beat is probe-only: it has no ``on_progress_boundary``
        fallback, so a sink written against the three-beat protocol sees exactly
        the phase and step boundaries it saw before — not one extra.
        """
        host = _ExitHost(EXIT_FINISHED)
        sink = _ThreeBeatSink()
        host.drive(sink)
        assert sink.boundaries == [(0, True), (1, False), (1, True), (2, False)]

    def test_a_museless_engine_drives_every_exit_without_touching_a_callback(self):
        """c42: the museless run stays the default path on all three exits."""
        for reason in EXIT_REASONS:
            host = _ExitHost(reason)
            engine = PresenceEngine(io=host.io(), cadence=UpdateCadence(every_steps=1))
            host.drive(engine)
            assert host.guided == []

    def test_a_raising_terminal_beat_degrades_visibly_and_never_aborts(self):
        """C3, on the new beat: the last beat cannot take the drive with it."""

        class _ExplodingSink(_ThreeBeatSink):
            def on_terminal_boundary(self, *, step_count: int = 0):
                raise RuntimeError("sink exploded on the way out")

        host = _ExitHost(EXIT_FINISHED)
        outcome = host.drive(_ExplodingSink())
        assert outcome.exit_reason == EXIT_FINISHED
        assert outcome.result.summary == _ExitHost.SUMMARY
        assert [d.code for d in outcome.degradations].count(DEGRADED_PRESENCE) == 1

    def test_a_raising_terminal_beat_is_not_retried_at_the_synthesis_notice(self):
        """The latch is set BEFORE the call: one turn, raise or not."""

        class _ExplodingSink(_ThreeBeatSink):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0

            def on_terminal_boundary(self, *, step_count: int = 0):
                self.attempts += 1
                raise RuntimeError("sink exploded on the way out")

        sink = _ExplodingSink()
        host = _ExitHost(EXIT_BUDGET)  # the exit that DOES force a synthesis turn
        host.drive(sink)
        assert sink.attempts == 1


class TestTheTerminalTriggerIsStructurallySingle:
    """Exactly one trigger, in exactly one place — proved over the AST.

    The bug this replaces was a *placement* bug: the beat rode a phase notice
    that only some exits reach. A behavioural test can show the three exits that
    exist today fire once each; these show there is no second call site for a
    fourth path to reach, and no ``terminal`` flag left on the per-step beat for
    a future edit to re-tangle.
    """

    @staticmethod
    def _loop_tree() -> ast.Module:
        return ast.parse(LoopSources().read_text(encoding="utf-8"))

    def test_the_drive_end_beat_has_exactly_one_call_site(self):
        tree = self._loop_tree()
        callers = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            for inner in ast.walk(node)
            if isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Name)
            and inner.func.id == "_presence_terminal"
        ]
        assert callers == ["run"]

    def test_the_per_step_beat_carries_no_terminal_flag(self):
        tree = self._loop_tree()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_presence_boundary":
                names = [a.arg for a in node.args.args + node.args.kwonlyargs]
                assert "terminal" not in names
                break
        else:  # pragma: no cover - the function must exist
            raise AssertionError("_presence_boundary not found")

    def test_the_drive_end_beat_reads_no_turn_budget(self):
        """c22: no fourth consumer of the two budgets enters through this door."""
        tree = self._loop_tree()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_presence_terminal":
                attributes = {
                    inner.attr for inner in ast.walk(node) if isinstance(inner, ast.Attribute)
                }
                assert not attributes & {"turn_budget", "reading_budget"}
                break
        else:  # pragma: no cover - the function must exist
            raise AssertionError("_presence_terminal not found")
