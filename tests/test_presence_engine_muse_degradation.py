"""Part of the presence_engine tests (split from test_presence_engine.py)."""

from __future__ import annotations

import ast

import pytest

from embodiment.contract import ContextPacket
from embodiment.presence import UpdateCadence
from embodiment.presence_engine import (
    BOUNDARY_CADENCE_TICK,
    MODE_CORTEX_ONLY,
    SOURCE_CORTEX,
    SOURCE_MUSE,
    MuseComment,
)
from tests._presence_engine_support import (
    _ENGINE_SRC,
    _FAULT_CLASSES,
    _FAULT_IDS,
    _DrainMuse,
    _engine,
    _FakeMuse,
    _RecordingIO,
)


class TestMuseDegradation:
    """C3: a failing muse degrades to cortex-only, visibly and once."""

    def test_a_raising_muse_records_the_failure_and_the_transition(self):
        muse = _FakeMuse(raises=True)
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        records = engine.snapshot()["records"]
        assert [(r.point, r.degraded) for r in records] == [
            (f"muse:{BOUNDARY_CADENCE_TICK}", True),
            ("muse:degraded-off", True),
        ]
        transition = [c for c in engine.snapshot()["chat"] if c.get("degraded") == "muse"]
        assert len(transition) == 1
        assert "muse endpoint refused connection" in transition[0]["detail"]
        assert any("muse unavailable" in line for line in io.rendered)

    def test_the_degradation_notice_never_lands_ahead_of_the_beat(self):
        # The operator hears the acknowledgment first; a muse notice comments on
        # a beat, so it can never precede it in either the render or the ledger.
        muse = _FakeMuse(raises=True)
        engine, io = _engine(muse=muse)
        engine.acknowledge(ContextPacket(original="x", ack="on it"))
        assert io.rendered == [
            "presence: on it",
            "presence: (muse unavailable — continuing cortex-only)",
        ]
        chat = engine.snapshot()["chat"]
        assert chat[0]["text"] == "on it"
        assert chat[1]["degraded"] == SOURCE_MUSE

    def test_the_muse_is_not_retried_after_it_degrades(self):
        muse = _FakeMuse(raises=True)
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        engine.on_progress_boundary(step_count=2)
        engine.on_progress_boundary(step_count=3)
        assert len(muse.boundaries) == 1
        assert sum("muse unavailable" in line for line in io.rendered) == 1

    def test_presence_survives_a_degraded_muse(self):
        muse = _FakeMuse(raises=True)
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)  # muse dies here
        engine.on_progress_boundary(step_count=2)  # structural presence continues
        assert any("still working — step 3/40" in line for line in io.rendered)

    def test_a_degraded_muse_never_silently_disappears(self):
        muse = _FakeMuse(raises=True)
        engine, _ = _engine(muse=muse)
        engine.acknowledge(ContextPacket(original="x"))
        # Nothing about the failure is inferred — it is in the ledger verbatim.
        assert any(r.degraded for r in engine.records)


# ── 3a. the DRAIN-shaped seam (t10b) ──────────────────────────────────────────


class TestDrainSeam:
    """The revised seam: consider-then-drain, so the pump never waits on a mind.

    Deviation ``d1`` put the muse on its own thread, which means an insight is
    almost never ready at the boundary that asked for it. The engine therefore
    *offers* every boundary (``consider``) and *collects* whatever finished in
    the meantime (``drain``) — and an empty drain is the normal case, not a
    fault. The engine itself stays thread-free: it only ever makes two
    non-blocking calls.
    """

    def test_a_boundary_is_offered_then_whatever_is_ready_is_collected(self):
        muse = _DrainMuse()
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=4)
        assert [b.kind for b in muse.considered] == [BOUNDARY_CADENCE_TICK]
        assert muse.drained_at == [4]

    def test_an_empty_drain_is_normal_and_the_beat_still_lands(self):
        muse = _DrainMuse()
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        turns = engine.on_progress_boundary(step_count=1)
        assert [t.source for t in turns] == [SOURCE_CORTEX]
        assert io.rendered == ["presence: still working — step 3/40"]
        assert engine.muse_degraded is False
        assert [(r.point, r.degraded) for r in engine.records] == [
            (f"muse:{BOUNDARY_CADENCE_TICK}", False)
        ]

    def test_an_insight_drained_at_a_later_boundary_still_lands(self):
        # The whole point of the drain: an insight reasoned about step 1 arrives
        # at step 2, and the pump renders and injects it there.
        muse = _DrainMuse()
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        muse.ready.append(MuseComment(text="the parser is the risk", guidance="read parser.py"))
        engine.on_progress_boundary(step_count=2)
        assert "presence: the parser is the risk" in io.rendered
        assert io.guided == ["read parser.py"]

    def test_several_ready_comments_all_land_in_order(self):
        muse = _DrainMuse([MuseComment(text="first"), MuseComment(text="second", tokens=12)])
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        turns = engine.on_progress_boundary(step_count=1)
        assert [t.source for t in turns] == [SOURCE_MUSE, SOURCE_MUSE]
        assert io.rendered == ["presence: first", "presence: second"]
        assert [(r.point, r.tokens) for r in engine.records] == [
            (f"muse:{BOUNDARY_CADENCE_TICK}", None),
            (f"muse:{BOUNDARY_CADENCE_TICK}", 12),
        ]

    def test_a_raising_consider_degrades_visibly_and_never_propagates(self):
        muse = _DrainMuse(consider_raises=ConnectionRefusedError("dead port"))
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        assert any("muse unavailable" in line for line in io.rendered)

    def test_a_raising_drain_degrades_visibly_and_never_propagates(self):
        muse = _DrainMuse(drain_raises=TimeoutError("the drain wedged"))
        engine, io = _engine(muse=muse)
        engine.on_operator_message("hurry")
        assert engine.muse_degraded is True
        assert io.guided == ["hurry"]  # the engine's own work still landed

    def test_a_seam_reporting_itself_degraded_is_unbound_after_its_last_words(self):
        muse = _DrainMuse([MuseComment(text="last thought")], degradation="the endpoint died")
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        # The last words land FIRST; the notice comments on the beat, so it can
        # never precede it.
        assert io.rendered == [
            "presence: last thought",
            "presence: (muse unavailable — continuing cortex-only)",
        ]
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        detail = [c for c in engine.snapshot()["chat"] if c.get("degraded") == SOURCE_MUSE][0]
        assert "the endpoint died" in detail["detail"]

    def test_a_seam_that_reports_degraded_is_never_consulted_again(self):
        muse = _DrainMuse(degradation="gone")
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        engine.on_progress_boundary(step_count=2)
        engine.on_progress_boundary(step_count=3)
        assert len(muse.considered) == 1
        assert sum("muse unavailable" in line for line in io.rendered) == 1

    def test_a_raising_health_probe_degrades_like_any_other_fault(self):
        muse = _DrainMuse(degradation_raises=True)
        engine, io = _engine(muse=muse)
        engine.acknowledge(ContextPacket(original="x", ack="on it"))
        assert engine.muse_degraded is True
        assert any("muse unavailable" in line for line in io.rendered)

    def test_a_drain_returning_junk_is_tolerated(self):
        muse = _DrainMuse()
        muse.ready = None  # type: ignore[assignment]
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        assert io.rendered == ["presence: still working — step 3/40"]


class TestDegradationNoticeOrdering:
    """A muse notice comments on a beat — it can never land ahead of one."""

    def test_the_notice_follows_the_structural_update_it_comments_on(self):
        muse = _FakeMuse(raises=True)
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.on_progress_boundary(step_count=1)
        assert io.rendered == [
            "presence: still working — step 3/40",
            "presence: (muse unavailable — continuing cortex-only)",
        ]

    def test_the_notice_follows_the_relay_it_comments_on(self):
        muse = _FakeMuse(raises=True)
        engine, io = _engine(muse=muse)
        engine.on_operator_message("hurry")
        assert io.rendered == [
            "→ cortex: hurry",
            "presence: (muse unavailable — continuing cortex-only)",
        ]


class TestPublicEntryPointsNeverRaise:
    """Every public PresenceSink entry point degrades, never raises (C3, t8).

    Reuses t7's existing degradation-recording mechanism (``_degrade_muse``,
    the ``muse:<boundary>`` / ``muse:degraded-off`` record pair, the rendered
    notice, the mode transition to cortex-only) — no second ledger is
    invented here, exactly as t9 (a later wave) will need one consistent shape
    to build a degradation ledger over.
    """

    @pytest.mark.parametrize("fault", _FAULT_CLASSES, ids=_FAULT_IDS)
    def test_acknowledge_never_raises_and_degrades_visibly(self, fault):
        muse = _FakeMuse(raises=fault)
        engine, io = _engine(muse=muse)
        # Must not raise, regardless of fault type.
        turns = engine.acknowledge(ContextPacket(original="fix the bug", ack="on it"))
        assert isinstance(turns, list)
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        assert any(r.degraded for r in engine.records)
        assert any("muse unavailable" in line for line in io.rendered)

    @pytest.mark.parametrize("fault", _FAULT_CLASSES, ids=_FAULT_IDS)
    def test_on_operator_message_never_raises_and_degrades_visibly(self, fault):
        muse = _FakeMuse(raises=fault)
        engine, io = _engine(muse=muse)
        turns = engine.on_operator_message("hurry up")
        assert isinstance(turns, list)
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        assert any(r.degraded for r in engine.records)
        assert any("muse unavailable" in line for line in io.rendered)
        # The operator's own relay still landed — a failing muse never costs
        # the engine's own (non-muse) work for this beat.
        assert io.guided == ["hurry up"]

    @pytest.mark.parametrize("fault", _FAULT_CLASSES, ids=_FAULT_IDS)
    def test_on_progress_boundary_never_raises_and_degrades_visibly(self, fault):
        muse = _FakeMuse(raises=fault)
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        turns = engine.on_progress_boundary(step_count=1)
        assert isinstance(turns, list)
        assert engine.mode == MODE_CORTEX_ONLY
        assert engine.muse_degraded is True
        assert any(r.degraded for r in engine.records)
        assert any("muse unavailable" in line for line in io.rendered)

    @pytest.mark.parametrize("fault", _FAULT_CLASSES, ids=_FAULT_IDS)
    def test_presence_keeps_working_after_any_fault_class(self, fault):
        # A degraded muse drops to cortex-only PERMANENTLY (never retried) —
        # structural presence (acknowledge, relay, structural updates) must
        # keep functioning on every subsequent beat regardless of which fault
        # class caused the drop.
        muse = _FakeMuse(raises=fault)
        engine, io = _engine(muse=muse, cadence=UpdateCadence(every_steps=1))
        engine.acknowledge(ContextPacket(original="do x", ack="on it"))
        engine.on_operator_message("keep going")
        engine.on_progress_boundary(step_count=1)
        assert "presence: on it" in io.rendered
        assert "→ cortex: keep going" in io.rendered
        assert any("still working" in line for line in io.rendered)


# ── 4. no clock ───────────────────────────────────────────────────────────────


class TestNoClock:
    """The engine never reads a clock; a timestamp only ever comes injected."""

    def test_module_imports_no_clock_or_thread_module(self):
        tree = ast.parse(_ENGINE_SRC.read_text(encoding="utf-8"))
        forbidden = {"time", "threading", "datetime", "subprocess", "asyncio", "sched"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, alias.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, node.module

    def test_no_clock_means_no_at_key_rather_than_a_fabricated_zero(self):
        cadence = UpdateCadence(every_steps=1, on_phase_change=False, max_updates=1)
        engine, io = _engine(cadence=cadence)
        engine.on_progress_boundary(step_count=1)
        engine.on_progress_boundary(step_count=2)  # capped
        engine.on_operator_message("hello")
        capped = [c for c in engine.snapshot()["chat"] if c.get("capped")][0]
        assert "at" not in capped
        assert "at" not in engine.snapshot()["injections"][0]

    def test_an_injected_clock_stamps_the_records(self):
        cadence = UpdateCadence(every_steps=1, on_phase_change=False, max_updates=1)
        engine, io = _engine(cadence=cadence, clock=lambda: 1234.5)
        engine.on_progress_boundary(step_count=1)
        engine.on_progress_boundary(step_count=2)  # capped
        engine.on_operator_message("hello")
        capped = [c for c in engine.snapshot()["chat"] if c.get("capped")][0]
        assert capped["at"] == 1234.5
        assert engine.snapshot()["injections"][0]["at"] == 1234.5

    def test_cadence_never_consults_wall_clock_state(self):
        # Identical step/phase inputs produce identical decisions, always.
        cadence = UpdateCadence(every_steps=4, on_phase_change=False)
        first, io_a = _engine(cadence=cadence)
        second, io_b = _engine(cadence=cadence)
        for step in range(1, 10):
            first.on_progress_boundary(step_count=step)
            second.on_progress_boundary(step_count=step)
        assert io_a.rendered == io_b.rendered


# ── 5. narrate is the ONE swallowing callback ─────────────────────────────────


class TestNarrate:
    """A voice hook can never disturb the text path; nothing else is swallowed."""

    def test_narrate_runs_after_render_with_the_same_text(self):
        engine, io = _engine()
        engine.acknowledge(ContextPacket(original="x", ack="on it"))
        assert io.rendered == ["presence: on it"]
        assert io.narrated == ["on it"]

    def test_a_raising_narrate_never_disturbs_the_text_path(self):
        io = _RecordingIO()
        io.narrate_raises = True
        engine, io = _engine(io, cadence=UpdateCadence(every_steps=1))
        engine.acknowledge(ContextPacket(original="x", ack="on it"))
        engine.on_progress_boundary(step_count=1)
        assert io.rendered == ["presence: on it", "presence: still working — step 3/40"]
        assert io.narrated == ["on it", "still working — step 3/40"]

    def test_relay_lines_are_rendered_but_not_narrated(self):
        engine, io = _engine()
        engine.on_operator_message("focus on config")
        assert io.rendered == ["→ cortex: focus on config"]
        assert io.narrated == []

    def test_a_raising_render_stays_visible(self):
        io = _RecordingIO()
        io.render_raises = True
        engine, io = _engine(io)
        packet = ContextPacket(original="x", ack="on it")
        with pytest.raises(RuntimeError, match="tty gone"):
            engine.acknowledge(packet)

    def test_a_raising_poll_stays_visible(self):
        io = _RecordingIO()
        io.poll_raises = True
        engine, io = _engine(io)
        with pytest.raises(RuntimeError, match="stdin gone"):
            engine.on_progress_boundary(step_count=1)

    def test_a_raising_guidance_appender_stays_visible(self):
        io = _RecordingIO()
        io.guide_raises = True
        engine, io = _engine(io)
        with pytest.raises(RuntimeError, match="flight plane unwritable"):
            engine.on_operator_message("hurry")
