"""Part of the presence_engine tests (split from test_presence_engine.py)."""

from __future__ import annotations

import dataclasses
import inspect

import pytest

from embodiment.contract import SENSES_CHAT_KINDS, ContextPacket
from embodiment.presence import UpdateCadence
from embodiment.presence_engine import (
    BOUNDARY_CADENCE_TICK,
    BOUNDARY_INTAKE,
    BOUNDARY_OPERATOR_INPUT,
    BOUNDARY_SYNTHESIS,
    MODE_CORTEX_ONLY,
    MODE_OFF,
    SOURCE_MUSE,
    SOURCE_PACKET,
    BoundaryContext,
    MuseComment,
    MusePullSeam,
    MuseSeam,
    PresenceEngine,
    PresenceSink,
    PresenceTurn,
)
from tests._presence_engine_support import (
    _DrainMuse,
    _engine,
    _FakeMuse,
    _imported_modules,
    _LaggingMuse,
    _RecordingIO,
    _ThreeBeatSink,
)
from tests._presence_engine_support_exit import _SynthesisHost

# ── 6. the off lane ───────────────────────────────────────────────────────────


class TestOffLane:
    """A disarmed engine is a strict no-op everywhere."""

    def test_every_beat_is_a_strict_no_op(self):
        muse = _FakeMuse([MuseComment(text="never spoken")])
        io = _RecordingIO(pending=["hello?"])
        engine, io = _engine(io, muse=muse, enabled=False)
        assert engine.mode == MODE_OFF
        assert engine.active is False
        assert engine.acknowledge(ContextPacket(original="x", ack="on it")) == []
        assert engine.on_progress_boundary(step_count=5, phase_changed=True) == []
        assert engine.on_operator_message("anything") == []
        assert io.dispatched == []
        assert io.guided == []
        assert io.rendered == []
        assert io.polls == 0
        assert muse.boundaries == []
        assert engine.snapshot() == {"records": [], "chat": [], "injections": []}


# ── 7. history provider ───────────────────────────────────────────────────────


class TestHistoryProvider:
    """Optional history threading; a broken provider degrades visibly, once."""

    def test_history_reaches_the_muse(self):
        muse = _FakeMuse()
        engine, _ = _engine(muse=muse, history_provider=lambda: [{"role": "user", "text": "hi"}])
        engine.acknowledge(ContextPacket(original="x"))
        assert muse.boundaries[0].history == [{"role": "user", "text": "hi"}]

    def test_a_raising_provider_is_recorded_and_then_left_alone(self):
        calls = {"n": 0}

        def boom():
            calls["n"] += 1
            raise RuntimeError("history store gone")

        muse = _FakeMuse()
        engine, _ = _engine(muse=muse, history_provider=boom)
        engine.acknowledge(ContextPacket(original="x"))
        engine.on_operator_message("still there?")
        assert calls["n"] == 1  # latched off after the first failure
        assert [(r.point, r.degraded) for r in engine.records if r.point == "history"] == [
            ("history", True)
        ]
        assert muse.boundaries[0].history is None

    def test_no_provider_means_no_history(self):
        muse = _FakeMuse()
        engine, _ = _engine(muse=muse)
        engine.acknowledge(ContextPacket(original="x"))
        assert muse.boundaries[0].history is None


def test_presence_engine_imports_no_front_module():
    """The ported import-graph pin: fronts depend on the engine, never reverse."""
    modules = _imported_modules()
    forbidden = {
        "embodiment.cli",
        "embodiment.cli._commands",
        "embodiment.cli._output",
        "embodiment.cli._errors",
        "embodiment.explain",
        "embodiment.explain.catalog",
        "embodiment.__main__",
    }
    assert not (modules & forbidden), (
        "presence_engine must not import any front module — fronts depend on it, "
        f"never the reverse (found: {modules & forbidden})"
    )
    assert not any(m.startswith(("embodiment.cli", "embodiment.explain")) for m in modules)


def test_presence_engine_imports_no_colleague():
    modules = _imported_modules()
    assert not any(m.split(".")[0] == "colleague" for m in modules)


def test_presence_engine_imports_only_stdlib_and_embodiment():
    stdlib_ok = {"__future__", "dataclasses", "typing"}
    for module in _imported_modules():
        top = module.split(".")[0]
        assert module in stdlib_ok or top == "embodiment", module


class TestNoPresenceEventStream:
    """c33: presence stays loop-internal — no pub/sub, no emitter, no listeners."""

    def test_engine_exposes_no_stream_surface(self):
        forbidden = {
            "subscribe",
            "unsubscribe",
            "emit",
            "publish",
            "broadcast",
            "add_listener",
            "remove_listener",
            "listeners",
            "on_event",
            "events",
            "event_stream",
        }
        assert not (set(dir(PresenceEngine)) & forbidden)

    def test_module_defines_no_emitter_helper(self):
        import embodiment.presence_engine as mod

        forbidden = {"emit", "publish", "subscribe", "broadcast", "EventStream", "PresenceEvent"}
        assert not (set(vars(mod)) & forbidden)

    def test_snapshot_is_a_pull_only_artifact_fold(self):
        engine, _ = _engine()
        engine.acknowledge(ContextPacket(original="x", ack="on it"))
        snap = engine.snapshot()
        assert set(snap) == {"records", "chat", "injections"}
        # Pulling twice is idempotent and mutating the copy cannot reach back in.
        snap["chat"].append({"kind": "talk", "text": "forged"})
        snap["chat"][0]["text"] = "tampered"
        assert engine.snapshot()["chat"] == [
            {"kind": "ack", "text": "on it", "source": SOURCE_PACKET}
        ]


# ── 9. the seams t4 and t10 must conform to ───────────────────────────────────


class TestSeamContracts:
    """The published shapes the not-yet-built cortex loop and muse plug into."""

    def test_engine_satisfies_the_presence_sink_protocol(self):
        engine, _ = _engine()
        assert isinstance(engine, PresenceSink)

    def test_a_bare_callable_satisfies_the_muse_pull_seam_protocol(self):
        # t7's synchronous shape, still accepted (t10b keeps the compat lane).
        assert isinstance(_FakeMuse(), MusePullSeam)
        assert isinstance(lambda boundary: None, MusePullSeam)

    def test_the_primary_seam_is_the_drain_shape(self):
        assert isinstance(_DrainMuse(), MuseSeam)
        assert not isinstance(_FakeMuse(), MuseSeam)
        members = {name for name in vars(MuseSeam) if not name.startswith("_")}
        assert members == {"consider", "drain", "degradation"}

    def test_every_exported_name_resolves(self):
        import embodiment.presence_engine as mod

        for name in mod.__all__:
            assert hasattr(mod, name), name

    def test_presence_sink_names_exactly_the_loop_facing_beats(self):
        members = {
            name for name in vars(PresenceSink) if not name.startswith("_") and name != "active"
        }
        assert members == {"acknowledge", "on_operator_message", "on_progress_boundary"}

    def test_progress_boundary_signature_is_keyword_only(self):
        sig = inspect.signature(PresenceEngine.on_progress_boundary)
        params = [p for name, p in sig.parameters.items() if name != "self"]
        assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in params)
        assert [p.name for p in params] == ["step_count", "phase_changed"]

    def test_muse_comment_defaults_are_inert(self):
        comment = MuseComment()
        assert comment.text == ""
        assert comment.guidance == ""
        assert comment.tokens is None
        assert comment.latency is None

    def test_boundary_context_is_frozen(self):
        boundary = BoundaryContext(kind=BOUNDARY_INTAKE)
        with pytest.raises(dataclasses.FrozenInstanceError):
            boundary.kind = "other"

    def test_presence_turn_defaults(self):
        turn = PresenceTurn(kind="ack", source="packet")
        assert turn.chat_entry is None
        assert turn.injection is None


class TestTerminalBoundaryDrainsWithoutConsidering:
    """Issue #17: the last counsel of a drive must not be structurally lost.

    Measured before the fix: exactly one ``muse-insight-late`` drop per run in 4
    of 4 runs — 25% of all counsel produced
    (``docs/live-test-results/muse-cycle-baseline.md``). The insight that
    stranded was the one started by the ``consider()`` on the loop's final
    boundary, so draining harder cannot reach zero: that session must not start.
    """

    def test_the_terminal_beat_drains_and_starts_no_session(self):
        muse = _DrainMuse(ready=[MuseComment(text="you never ran the tests", tokens=7)])
        engine, io = _engine(muse=muse)
        turns = engine.on_terminal_boundary(step_count=13)
        assert muse.considered == []  # THE contract: no session starts here
        assert muse.drained_at == [13]
        assert [t.source for t in turns] == [SOURCE_MUSE]
        assert io.rendered == ["presence: you never ran the tests"]

    def test_every_other_beat_still_considers(self):
        muse = _DrainMuse()
        engine, _ = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.acknowledge(ContextPacket(original="do x"))
        engine.on_operator_message("faster")
        engine.on_progress_boundary(step_count=1)
        engine.on_terminal_boundary(step_count=2)
        assert [b.kind for b in muse.considered] == [
            BOUNDARY_INTAKE,
            BOUNDARY_OPERATOR_INPUT,
            BOUNDARY_CADENCE_TICK,
        ]
        assert len(muse.drained_at) == 4  # every beat drains; only three consider

    def test_the_terminal_boundary_carries_its_own_kind(self):
        muse = _DrainMuse(ready=[MuseComment(text="one last thought")])
        engine, _ = _engine(muse=muse)
        engine.on_terminal_boundary(step_count=4)
        snap = engine.snapshot()
        assert [(r.point, r.degraded) for r in snap["records"]] == [
            (f"muse:{BOUNDARY_SYNTHESIS}", False)
        ]
        assert snap["chat"][-1]["kind"] in SENSES_CHAT_KINDS

    def test_the_terminal_beat_is_never_cadence_gated_or_capped(self):
        """Delivery is not narration: the cap bounds chatter, never the drain."""
        muse = _DrainMuse()
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1, max_updates=1))
        engine.on_progress_boundary(step_count=1)
        engine.on_progress_boundary(step_count=2)  # capped
        assert any("update cap reached" in line for line in io.rendered)
        muse.ready = [MuseComment(text="the last word")]
        engine.on_terminal_boundary(step_count=3)
        assert io.rendered[-1] == "presence: the last word"

    def test_the_terminal_beat_never_speaks_for_the_cortex(self):
        """An empty terminal drain says nothing — it is a delivery beat only."""
        muse = _DrainMuse()
        engine, io = _engine(muse=muse)
        assert engine.on_terminal_boundary(step_count=9) == []
        assert not any("still working" in line for line in io.rendered)

    def test_a_museless_terminal_beat_is_a_strict_no_op(self):
        engine, io = _engine()
        assert engine.on_terminal_boundary(step_count=3) == []
        assert (io.rendered, io.guided, io.reads) == ([], [], 0)

    def test_a_disarmed_engine_ignores_the_terminal_beat(self):
        muse = _DrainMuse(ready=[MuseComment(text="never heard")])
        engine, io = _engine(muse=muse, enabled=False)
        assert engine.on_terminal_boundary(step_count=1) == []
        assert (muse.considered, muse.drained_at, io.rendered) == ([], [], [])

    def test_a_failing_terminal_drain_degrades_and_never_raises(self):
        muse = _DrainMuse(drain_raises=RuntimeError("muse endpoint refused connection"))
        engine, io = _engine(muse=muse)
        assert engine.on_terminal_boundary(step_count=2) == []
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        points = [(r.point, r.degraded) for r in engine.records]
        assert (f"muse:{BOUNDARY_SYNTHESIS}", True) in points
        assert any("muse unavailable" in line for line in io.rendered)

    def test_terminal_boundary_signature_is_keyword_only(self):
        sig = inspect.signature(PresenceEngine.on_terminal_boundary)
        params = [p for name, p in sig.parameters.items() if name != "self"]
        assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in params)
        assert [p.name for p in params] == ["step_count"]

    def test_the_terminal_beat_is_an_optional_fourth_beat_not_a_protocol_change(self):
        """A three-beat sink is still a ``PresenceSink``; the beat is probed for."""
        assert isinstance(_ThreeBeatSink(), PresenceSink)
        members = {
            name for name in vars(PresenceSink) if not name.startswith("_") and name != "active"
        }
        assert "on_terminal_boundary" not in members


class TestTheLoopDrivesTheTerminalBoundary:
    """End to end through the real loop: the synthesis turn is the last chance."""

    def test_no_session_starts_on_the_synthesis_boundary(self):
        host = _SynthesisHost()
        muse = _LaggingMuse()
        engine = PresenceEngine(io=host.io(), muse=muse, cadence=UpdateCadence(every_steps=1))
        host.drive(engine)
        assert BOUNDARY_SYNTHESIS not in [b.kind for b in muse.considered]
        # Every considered boundary drained; the terminal beat drained ONE more.
        assert len(muse.drained_at) == len(muse.considered) + 1
        assert [r.point for r in engine.records].count(f"muse:{BOUNDARY_SYNTHESIS}") == 1

    def test_drained_counsel_reaches_the_synthesis_turns_messages(self):
        """The counsel that used to strand at close now lands in the last turn."""
        host = _SynthesisHost()
        muse = _LaggingMuse()
        engine = PresenceEngine(io=host.io(), muse=muse, cadence=UpdateCadence(every_steps=1))
        outcome = host.drive(engine)
        # One reading turn (the reserved synthesis turn is held out of the
        # reading budget) plus the synthesis turn itself.
        assert outcome.result.stats.model_turns == 2
        assert len(host.messages_at_turn) == 2
        last_counsel = f"counsel on {muse.considered[-1].kind}@{muse.considered[-1].step_count}"
        assert host.guided[-1] == last_counsel
        contents = [str(m.get("content", "")) for m in host.synthesis_turn()]
        assert last_counsel in contents

    def test_a_three_beat_sink_keeps_todays_behaviour_exactly(self):
        host = _SynthesisHost()
        sink = _ThreeBeatSink()
        host.drive(sink)
        # The optional beat is probed for, never required: an older sink still
        # sees the synthesis phase as an ordinary phase-changed boundary.
        assert (1, True) in sink.boundaries
