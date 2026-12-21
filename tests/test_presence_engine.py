"""Tests for embodiment.presence_engine — the cortex+muse presence pump (t7).

Covers:

1. ``PresenceIO`` keeps EXACTLY eight plain callables, all defaulted to no-ops;
   ``narrate`` is the ONE exception-swallowing callback and every other
   callback's failure stays visible to the host.
2. The beats drive through injected callbacks with no TTY, no thread and NO
   CLOCK — the cadence is step/phase-based and the only timestamp the engine can
   write comes from an injected ``clock`` (default ``None`` ⇒ no ``at`` key at
   all, never a fabricated zero).
3. The museless run is the DEFAULT tested path (c42): every beat works with no
   muse configured and makes zero muse calls. The optional muse attaches as an
   advisory seam whose arrival, silence and failure are each recorded (C3).
4. AST guards: the engine imports no front module (the ported import-graph pin),
   no clock/thread module, and no ``colleague``.
5. The engine exposes NO external presence event stream (c33) — ``snapshot()``
   is a pull-only artifact fold, not a pub/sub surface.
6. Fault-injection hardening (t8): each of the four named fault classes (dead
   port, request error, overflow, lossy JSON) degrades every public
   PresenceSink entry point (``acknowledge``, ``on_operator_message``,
   ``on_progress_boundary``) visibly and never raises, reusing t7's existing
   ``_degrade_muse`` mechanism rather than a second one.
7. The TERMINAL boundary (issue #17, plan task t4): the loop's last beat
   **drains without considering** — it delivers counsel into the one turn that
   can still use it and starts no session of its own, because a session started
   there is precisely the one that strands undrained at close.
8. That beat fires at DRIVE END, on every exit reason (issue #23, task t25).
   It used to ride the forced-synthesis phase notice, which a clean ``finish``
   never reaches — so the exit the measured baseline actually took fired zero
   terminal beats. One trigger, one place, all three exits, never twice.
"""

from __future__ import annotations

import dataclasses

from embodiment.contract import SENSES_CHAT_KINDS, ContextPacket
from embodiment.presence import UpdateCadence
from embodiment.presence_engine import (
    BOUNDARY_CADENCE_TICK,
    BOUNDARY_INTAKE,
    BOUNDARY_OPERATOR_INPUT,
    MODE_CORTEX_ONLY,
    MODE_MUSE,
    SOURCE_CORTEX,
    SOURCE_MUSE,
    SOURCE_OPERATOR,
    SOURCE_PACKET,
    MuseComment,
    PresenceEngine,
    PresenceExecutor,
    PresenceIO,
    build_presence_executor,
)
from tests._presence_engine_support import _engine, _FakeMuse, _RecordingIO

# ── 1. PresenceIO: eight no-op callables ──────────────────────────────────────


class TestPresenceIO:
    """The injected IO surface: eight plain callables, all defaulted to no-ops."""

    def test_exactly_eight_callables_named_as_the_contract_says(self):
        names = [f.name for f in dataclasses.fields(PresenceIO)]
        assert names == [
            "dispatch_to_cortex",
            "append_guidance",
            "read_flight",
            "render",
            "poll_operator_input",
            "feed_tail",
            "task_state",
            "narrate",
        ]
        assert len(names) == 8

    def test_every_default_is_a_callable_no_op(self):
        io = PresenceIO()
        assert io.dispatch_to_cortex("x") is None
        assert io.append_guidance("x") is None
        assert io.read_flight() == ""
        assert io.render("x") is None
        assert io.poll_operator_input() is None
        assert io.feed_tail() == ""
        assert io.task_state() is None
        assert io.narrate("x") is None

    def test_a_fully_defaulted_engine_drives_without_a_front(self):
        engine = PresenceEngine()
        assert engine.active is True
        assert engine.acknowledge(ContextPacket(original="do x", ack="on it")) != []
        assert engine.on_operator_message("hurry up") != []
        assert engine.snapshot()["chat"]


class TestBuildPresenceExecutor:
    """build_presence_executor binds the acting callbacks to the IO surface."""

    def test_binds_the_three_acting_callbacks(self):
        io = _RecordingIO()
        ex = build_presence_executor(io.io())
        assert isinstance(ex, PresenceExecutor)
        assert [f.name for f in dataclasses.fields(PresenceExecutor)] == [
            "dispatch_to_cortex",
            "guide_cortex",
            "read_flight",
        ]
        ex.dispatch_to_cortex("build it")
        ex.guide_cortex("look at config first")
        assert ex.read_flight() == io._flight
        assert io.dispatched == ["build it"]
        assert io.guided == ["look at config first"]

    def test_an_explicit_executor_overrides_the_one_built_from_io(self):
        io = _RecordingIO()
        seen: list[str] = []
        engine = PresenceEngine(
            io=io.io(),
            executor=PresenceExecutor(
                dispatch_to_cortex=seen.append,
                guide_cortex=seen.append,
                read_flight=lambda: "",
            ),
        )
        engine.acknowledge(ContextPacket(original="do x"))
        assert seen == ["do x"]
        assert io.dispatched == []

    def test_executor_carries_no_control_bearing_surface(self):
        # c41: the muse proposes, never decides. Nothing on the acting surface
        # can deny or rewrite a tool call — there is no such field to bind.
        names = {f.name for f in dataclasses.fields(PresenceExecutor)}
        assert not (names & {"deny", "rewrite", "pre_tool", "hooks", "approve"})


# ── 2. the beats, museless (the DEFAULT tested path, c42) ─────────────────────


class TestMuselessBeats:
    """Every beat works with no muse configured, making zero muse calls."""

    def test_default_mode_is_cortex_only_and_not_a_degradation(self):
        engine, _ = _engine()
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is False
        assert engine.active is True

    def test_acknowledge_dispatches_the_operators_verbatim_words(self):
        engine, io = _engine()
        original = "fix the null-deref bug in parser.py\n\n  (second line kept)"
        engine.acknowledge(ContextPacket(original=original, ack="on it — parser.py"))
        # The VERBATIM invariant: cortex receives the operator's own text, never
        # model output and never a normalized reading.
        assert io.dispatched == [original]

    def test_acknowledge_renders_the_packets_own_ack_with_no_model_call(self):
        engine, io = _engine()
        turns = engine.acknowledge(ContextPacket(original="do x", ack="on it — starting now"))
        assert [t.kind for t in turns] == ["ack"]
        assert [t.source for t in turns] == [SOURCE_PACKET]
        assert io.rendered == ["presence: on it — starting now"]
        # Museless: nothing was asked of any model, and no flight was read.
        assert io.reads == 0

    def test_acknowledge_without_an_ack_renders_nothing(self):
        engine, io = _engine()
        assert engine.acknowledge(ContextPacket(original="do x")) == []
        assert io.rendered == []
        assert io.dispatched == ["do x"]

    def test_acknowledge_tolerates_a_missing_packet(self):
        engine, io = _engine()
        assert engine.acknowledge(None) == []
        assert io.dispatched == []

    def test_operator_message_relays_verbatim_and_renders_the_relay(self):
        engine, io = _engine()
        turns = engine.on_operator_message("focus on the config module")
        assert io.guided == ["focus on the config module"]
        assert io.rendered == ["→ cortex: focus on the config module"]
        assert turns[0].injection == {
            "text": "focus on the config module",
            "source": SOURCE_OPERATOR,
        }
        assert engine.snapshot()["injections"] == [turns[0].injection]

    def test_blank_operator_message_is_a_no_op(self):
        engine, io = _engine()
        assert engine.on_operator_message("   ") == []
        assert engine.on_operator_message("") == []
        assert io.guided == []

    def test_progress_boundary_fires_a_structural_update_from_task_state(self):
        cadence = UpdateCadence(every_steps=2, on_phase_change=False, max_updates=4)
        engine, io = _engine(cadence=cadence)
        assert engine.on_progress_boundary(step_count=1) == []
        turns = engine.on_progress_boundary(step_count=2)
        assert [t.kind for t in turns] == ["update"]
        assert io.rendered == ["presence: still working — step 3/40"]
        # Sourced to cortex, never to a mind that does not exist in this run.
        assert engine.snapshot()["chat"] == [
            {"kind": "update", "text": "still working — step 3/40", "source": SOURCE_CORTEX}
        ]

    def test_structural_update_falls_back_to_flight_then_feed_tail(self):
        cadence = UpdateCadence(every_steps=1, on_phase_change=False)
        io = _RecordingIO(state="", flight="reading loop.py\nwriting loop.py")
        engine, io = _engine(io, cadence=cadence)
        engine.on_progress_boundary(step_count=1)
        assert io.rendered == ["presence: still working — writing loop.py"]
        assert io.reads == 1

    def test_a_fired_update_with_nothing_to_say_still_consumes_budget(self):
        cadence = UpdateCadence(every_steps=1, on_phase_change=False, max_updates=1)
        io = _RecordingIO(state="", flight="")
        engine, io = _engine(io, cadence=cadence)
        assert engine.on_progress_boundary(step_count=1) == []
        assert io.rendered == []
        # Budget consumed by the silent attempt — the next boundary is capped.
        engine.on_progress_boundary(step_count=2)
        assert any("update cap reached" in line for line in io.rendered)

    def test_updates_cap_and_the_cap_is_recorded_exactly_once(self):
        cadence = UpdateCadence(every_steps=2, on_phase_change=False, max_updates=2)
        engine, io = _engine(cadence=cadence)
        engine.on_progress_boundary(step_count=2)  # update 1
        engine.on_progress_boundary(step_count=4)  # update 2
        engine.on_progress_boundary(step_count=6)  # capped → recorded once
        engine.on_progress_boundary(step_count=8)  # already recorded → silent
        updates = [line for line in io.rendered if "still working" in line]
        assert len(updates) == 2
        capped = [c for c in engine.snapshot()["chat"] if c.get("capped")]
        assert len(capped) == 1
        assert sum("update cap reached" in line for line in io.rendered) == 1

    def test_live_operator_input_wins_over_a_proactive_update(self):
        cadence = UpdateCadence(every_steps=1, on_phase_change=False)
        io = _RecordingIO(pending=["are you almost done?"])
        engine, io = _engine(io, cadence=cadence)
        engine.on_progress_boundary(step_count=2)
        assert io.guided == ["are you almost done?"]
        assert not any("still working" in line for line in io.rendered)

    def test_phase_change_fires_an_update(self):
        engine, io = _engine(cadence=UpdateCadence(every_steps=99))
        engine.on_progress_boundary(step_count=1, phase_changed=True)
        assert any("still working" in line for line in io.rendered)

    def test_speaker_labels_the_rendered_lines(self):
        engine, io = _engine(speaker="Gwen")
        engine.acknowledge(ContextPacket(original="x", ack="on it"))
        assert io.rendered == ["Gwen: on it"]


# ── 3. the optional muse seam ─────────────────────────────────────────────────


class TestMuseSeam:
    """The muse is advisory: it proposes text and guidance, it never decides."""

    def test_muse_comment_is_rendered_and_recorded_as_chat(self):
        muse = _FakeMuse([MuseComment(text="the parser test is the risky one", tokens=41)])
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        assert engine.mode == MODE_MUSE
        turns = engine.on_progress_boundary(step_count=1)
        assert io.rendered == ["presence: the parser test is the risky one"]
        assert [t.source for t in turns] == [SOURCE_MUSE]
        snap = engine.snapshot()
        assert snap["chat"] == [
            {
                "kind": "update",
                "text": "the parser test is the risky one",
                "source": SOURCE_MUSE,
            }
        ]
        assert [(r.point, r.degraded, r.tokens) for r in snap["records"]] == [
            (f"muse:{BOUNDARY_CADENCE_TICK}", False, 41)
        ]

    def test_muse_guidance_rides_the_advisory_channel_only(self):
        muse = _FakeMuse([MuseComment(guidance="check the None branch first")])
        engine, io = _engine(muse=muse)
        turns = engine.on_operator_message("hurry")
        # The operator's words AND the muse's guidance both arrive as plain
        # advisory text through append_guidance — never as a tool-call decision.
        assert io.guided == ["hurry", "check the None branch first"]
        assert turns[-1].injection == {
            "text": "check the None branch first",
            "source": SOURCE_MUSE,
        }
        assert engine.snapshot()["injections"][-1]["source"] == SOURCE_MUSE

    def test_muse_sees_the_boundary_context(self):
        muse = _FakeMuse()
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.acknowledge(ContextPacket(original="do x"))
        engine.on_operator_message("faster")
        engine.on_progress_boundary(step_count=1)
        kinds = [b.kind for b in muse.boundaries]
        assert kinds == [BOUNDARY_INTAKE, BOUNDARY_OPERATOR_INPUT, BOUNDARY_CADENCE_TICK]
        tick = muse.boundaries[-1]
        assert tick.step_count == 1
        assert tick.task_state == "step 3/40"
        assert tick.flight == io._flight
        assert tick.feed_tail == io._flight
        assert tick.reason == "every-n"
        assert muse.boundaries[0].packet is not None
        assert muse.boundaries[1].operator_input == "faster"

    def test_a_silent_muse_is_still_a_recorded_invocation(self):
        muse = _FakeMuse([])  # returns None
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        turns = engine.on_progress_boundary(step_count=1)
        # A muse with nothing to add does not cancel the beat — the structural
        # line still fires, sourced honestly to cortex.
        assert [t.source for t in turns] == [SOURCE_CORTEX]
        assert io.rendered == ["presence: still working — step 3/40"]
        records = engine.snapshot()["records"]
        assert [(r.point, r.degraded) for r in records] == [
            (f"muse:{BOUNDARY_CADENCE_TICK}", False)
        ]

    def test_a_silent_muse_at_intake_says_nothing_at_all(self):
        muse = _FakeMuse([])
        engine, io = _engine(muse=muse)
        assert engine.acknowledge(ContextPacket(original="do x")) == []
        assert io.rendered == []

    def test_a_muse_comment_replaces_the_structural_update(self):
        muse = _FakeMuse([MuseComment(text="rethinking the fix")])
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        assert io.rendered == ["presence: rethinking the fix"]

    def test_a_mute_muse_still_yields_the_structural_update(self):
        muse = _FakeMuse([MuseComment(guidance="only guidance, no narration")])
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        assert "presence: still working — step 3/40" in io.rendered

    def test_muse_chat_kinds_stay_inside_the_shared_vocabulary(self):
        for kind in (BOUNDARY_INTAKE, BOUNDARY_OPERATOR_INPUT, BOUNDARY_CADENCE_TICK):
            muse = _FakeMuse([MuseComment(text="hi")])
            engine, _ = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
            if kind == BOUNDARY_INTAKE:
                engine.acknowledge(ContextPacket(original="x"))
            elif kind == BOUNDARY_OPERATOR_INPUT:
                engine.on_operator_message("x")
            else:
                engine.on_progress_boundary(step_count=1)
            entry = engine.snapshot()["chat"][-1]
            assert entry["kind"] in SENSES_CHAT_KINDS
