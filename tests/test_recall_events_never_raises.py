"""Part of the tests in ``test_recall_events.py``: never raises."""

from __future__ import annotations

import threading
from typing import Any, Callable

import pytest

from embodiment.daemon.recall_events import (
    DROP_RECALL_FAILED,
    LANDED_DROPPED,
    LANDED_FOLLOW_UP,
    PURPOSE_FOLLOW_UP,
    PURPOSE_REPLY,
    RECALL_EVENTS_COMPLETE_FAILED,
    RECALL_EVENTS_SEAM_FAILED,
    RECALL_EVENTS_SPEAK_FAILED,
    BackgroundRecall,
    CompletionRequest,
    Recalled,
    RecallEventsConfig,
    UnpromptedEvent,
)
from tests._recall_events_support import (
    FOLLOW_UP,
    MEMORY,
    WINDOW_S,
    FakeClock,
    Harness,
    _assert_exactly_one,
    _unprompted,
)

# ── degrade, never raise (C3) ────────────────────────────────────────────


class TestNeverRaises:
    def test_a_raising_speak_ends_the_reply_and_is_recorded(self) -> None:
        h = Harness()

        def speak(sentence: str) -> None:
            raise OSError("synthetic")

        h.app._speak = speak  # type: ignore[attr-defined]
        outcome = h.app.run_turn("q")
        assert outcome.spoken == ()
        assert RECALL_EVENTS_SPEAK_FAILED in [c for c, _ in h.records]

    def test_a_raising_stop_playback_is_recorded_and_the_restart_proceeds(self) -> None:
        h = Harness(contradicts=lambda m, s: True)

        def stop() -> None:
            raise OSError("synthetic")

        h.app._stop_playback = stop  # type: ignore[attr-defined]
        h.on_speak[1] = h.spawn.land
        h.app.run_turn("q")
        assert RECALL_EVENTS_SEAM_FAILED in [c for c, _ in h.records]
        assert h.spoken[-1] == "Here is the right answer."

    def test_a_raising_clock_is_recorded_and_late_arrivals_drop(self) -> None:
        h = Harness()
        h.app.run_turn("q")

        def clock() -> float:
            raise RuntimeError("synthetic")

        h.app._clock = clock  # type: ignore[attr-defined]
        h.spawn.land()
        _assert_exactly_one(h, LANDED_DROPPED)
        assert RECALL_EVENTS_SEAM_FAILED in [c for c, _ in h.records]

    def test_a_raising_spawn_drops_the_recall_and_still_replies(self) -> None:
        h = Harness()

        def spawn(job: Callable[[], None]) -> None:
            raise RuntimeError("synthetic: can't start new thread")

        h.app._spawn = spawn  # type: ignore[attr-defined]
        outcome = h.app.run_turn("q")
        assert outcome.spoken == ("First one.", "First two.", "First three.")
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_RECALL_FAILED: 1}

    @pytest.mark.parametrize("query", [None, 7, b"bytes"])
    def test_a_non_text_query_still_replies(self, query: Any) -> None:
        h = Harness()
        outcome = h.app.run_turn(query)
        assert outcome.spoken
        assert h.requests[0].query == ""

    def test_run_turn_after_close_says_nothing_and_records(self) -> None:
        h = Harness()
        h.app.close()
        outcome = h.app.run_turn("q")
        assert outcome.spoken == ()
        assert h.log == []
        assert h.records

    def test_a_raising_record_sink_is_counted_not_raised(self) -> None:
        def sink(code: str, reason: str) -> None:
            raise RuntimeError("synthetic sink fault")

        h = Harness()
        h.app._record_sink = sink  # type: ignore[attr-defined]
        h.app._unprompted._record_sink = sink  # type: ignore[attr-defined]
        h.texts[PURPOSE_REPLY] = RuntimeError("synthetic")
        h.app.run_turn("q")
        status = h.app.status()
        assert status["record_sink_failures"] == 1
        assert status["degradations"] == {RECALL_EVENTS_COMPLETE_FAILED: 1}
        seam, _, _ = _unprompted(record=sink, floor_held=lambda: 1 / 0)
        seam.offer(UnpromptedEvent(source="s", key="k", text="x."))
        assert seam.status()["record_sink_failures"] == 1


# ── the real threaded spawner, bounded ───────────────────────────────────


class TestThreaded:
    def test_the_default_spawner_runs_recall_off_the_turn_and_wait_is_bounded(self) -> None:
        release = threading.Event()
        spoken: list[str] = []
        clock = FakeClock()

        def recall(query: str) -> Recalled:
            release.wait(timeout=5.0)
            return Recalled(rendered=MEMORY, relevance=0.9)

        def complete(request: CompletionRequest) -> str:
            return FOLLOW_UP if request.purpose == PURPOSE_FOLLOW_UP else "Hello there."

        app = BackgroundRecall(
            recall=recall,
            complete=complete,
            speak=spoken.append,
            stop_playback=lambda: None,
            floor_held=lambda: False,
            clock=clock,
            config=RecallEventsConfig(
                follow_up_window_s=WINDOW_S, follow_up_threshold=0.5, head_start_s=0
            ),
        )
        app.run_turn("q")
        assert spoken == ["Hello there."]  # the turn did not wait on recall
        assert app.wait(timeout=0.01) is False  # still pending, bounded
        release.set()
        assert app.wait(timeout=5.0) is True
        assert spoken == ["Hello there.", FOLLOW_UP]
        assert app.status()["arrivals"][LANDED_FOLLOW_UP] == 1
