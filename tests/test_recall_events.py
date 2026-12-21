"""Tests for :mod:`embodiment.daemon.recall_events` — background recall (plan t13).

Every seam is injected: recall, complete, speak, ``stop_playback``,
``floor_held``, the clock and the thread spawner. The spawner is the lever that
keeps these deterministic: :class:`ManualSpawn` holds the recall job instead of
starting a thread, and the test runs it at the exact moment the case needs —
inside the first completion (before the first sentence), inside the speak of
sentence 1 (during the reply), or after :meth:`run_turn` returned (a late
arrival). One test drives the real threaded spawner, bounded by ``wait``.

All text here is synthetic. Nothing is copied from Gwen's store.
"""

from __future__ import annotations

from embodiment.daemon.recall_events import (
    DROP_BELOW_THRESHOLD,
    DROP_CLOSED,
    DROP_EMPTY,
    DROP_FLOOR_HELD,
    DROP_NO_THRESHOLD,
    DROP_NO_WINDOW,
    DROP_OUTSIDE_WINDOW,
    DROP_RECALL_FAILED,
    DROP_SUPERSEDED,
    DROP_UNSPEAKABLE,
    LANDED_BEFORE_FIRST_SENTENCE,
    LANDED_DROPPED,
    LANDED_DURING_REPLY,
    LANDED_FOLLOW_UP,
    PURPOSE_FOLLOW_UP,
    PURPOSE_REMAINDER,
    PURPOSE_REPLY,
    RECALL_EVENTS_COMPLETE_FAILED,
    RECALL_EVENTS_RECALL_FAILED,
    Recalled,
    RecallEventsConfig,
    ReplyOutcome,
)
from embodiment.turn import FALLBACK_TEXT
from tests._recall_events_support import (  # noqa: F401  (re-exported for other tests)
    COUNTERS,
    FIRST,
    FOLLOW_UP,
    MEMORY,
    REMAINDER,
    RESTART,
    THRESHOLD,
    WINDOW_S,
    WITH_MEMORY,
    FakeClock,
    Harness,
    ImmediateSpawn,
    ManualSpawn,
    _assert_exactly_one,
    _before,
    _dropped,
    _during,
    _follow_up,
    _timed,
    _unprompted,
)

# ── c59 / h47: a recall during the reply regenerates the remainder ────────


class TestRemainderRegeneration:
    def test_recall_after_sentence_one_of_three_regenerates_the_remainder(self) -> None:
        h = Harness()
        h.on_speak[1] = h.spawn.land  # the recall lands after sentence 1 of 3
        outcome = h.app.run_turn("where is the key?")

        assert h.spoken == ["First one.", "Second two.", "Second three."]
        # The first completion's unspoken sentences are dropped, never spliced.
        assert "First two." not in h.spoken
        assert "First three." not in h.spoken
        second = h.requests[1]
        assert second.purpose == PURPOSE_REMAINDER
        assert second.memory == MEMORY
        assert second.spoken == ("First one.",)
        assert second.query == "where is the key?"
        assert h.requests[0].memory == ""
        assert h.requests[0].spoken == ()
        assert isinstance(outcome, ReplyOutcome)
        assert outcome.regenerated is True
        assert outcome.restarted is False
        assert outcome.sentences_dropped == 2
        assert outcome.spoken == ("First one.", "Second two.", "Second three.")
        _assert_exactly_one(h, LANDED_DURING_REPLY)
        status = h.app.status()
        assert status["regenerations"] == 1
        assert status["sentences_dropped"] == 2
        assert h.stops == 0  # a remainder is not a restart; nothing is stopped

    def test_generation_starts_without_waiting_for_memory(self) -> None:
        h = Harness()
        h.app.run_turn("q")
        # The recall job was spawned and never ran; the reply was spoken anyway.
        assert len(h.spawn.jobs) == 1
        assert h.requests[0].memory == ""
        assert h.spoken == ["First one.", "First two.", "First three."]
        assert h.app.status()["pending"] == 1

    def test_recall_landing_before_the_first_sentence_feeds_the_whole_reply(self) -> None:
        h = Harness()
        h.on_complete[1] = h.spawn.land  # lands while the first completion runs
        outcome = h.app.run_turn("q")

        second = h.requests[1]
        assert second.purpose == PURPOSE_REPLY
        assert second.memory == MEMORY
        assert second.spoken == ()
        assert h.spoken == ["Remembered one.", "Remembered two."]
        assert outcome.sentences_dropped == 3
        _assert_exactly_one(h, LANDED_BEFORE_FIRST_SENTENCE)

    def test_an_empty_recall_during_the_reply_changes_nothing_and_is_dropped(self) -> None:
        h = Harness(recalled=Recalled(rendered="", relevance=None))
        h.on_speak[1] = h.spawn.land
        h.app.run_turn("q")
        assert h.spoken == ["First one.", "First two.", "First three."]
        assert len(h.requests) == 1
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_EMPTY: 1}

    def test_a_failed_remainder_completion_degrades_to_the_original_and_is_recorded(
        self,
    ) -> None:
        h = Harness()
        h.texts[PURPOSE_REMAINDER] = RuntimeError("synthetic gateway fault with words")
        h.on_speak[1] = h.spawn.land
        outcome = h.app.run_turn("q")
        assert h.spoken == ["First one.", "First two.", "First three."]
        assert outcome.regenerated is False
        assert [code for code, _ in h.records] == [RECALL_EVENTS_COMPLETE_FAILED]
        assert "words" not in h.records[0][1]

    def test_an_unspeakable_remainder_degrades_to_the_original(self) -> None:
        h = Harness(remainder="  ...  ")
        h.on_speak[1] = h.spawn.land
        h.app.run_turn("q")
        assert h.spoken == ["First one.", "First two.", "First three."]
        assert [code for code, _ in h.records] == [RECALL_EVENTS_COMPLETE_FAILED]

    def test_a_failed_recall_is_recorded_and_dropped(self) -> None:
        h = Harness(recalled=OSError("synthetic store fault quoting a record"))
        h.on_speak[1] = h.spawn.land
        h.app.run_turn("q")
        assert h.spoken == ["First one.", "First two.", "First three."]
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_RECALL_FAILED: 1}
        assert [code for code, _ in h.records] == [RECALL_EVENTS_RECALL_FAILED]
        assert "quoting" not in h.records[0][1]

    def test_a_garbage_recall_result_is_treated_as_empty(self) -> None:
        h = Harness(recalled=object())
        h.on_speak[1] = h.spawn.land
        h.app.run_turn("q")
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_EMPTY: 1}

    def test_a_plain_string_recall_result_is_accepted_as_rendered_memory(self) -> None:
        h = Harness(recalled=MEMORY)
        h.on_speak[1] = h.spawn.land
        h.app.run_turn("q")
        assert h.requests[1].memory == MEMORY
        _assert_exactly_one(h, LANDED_DURING_REPLY)

    def test_the_first_completion_failing_still_speaks(self) -> None:
        """The reply keeps the never-silent rule; only the follow-up is exempt."""
        h = Harness()
        h.texts[PURPOSE_REPLY] = RuntimeError("synthetic")
        h.app.run_turn("q")
        assert h.spoken == [FALLBACK_TEXT]
        assert [code for code, _ in h.records] == [RECALL_EVENTS_COMPLETE_FAILED]


# ── c60 / h48: a late recall becomes at most one follow-up ───────────────


class TestFollowUp:
    def test_a_late_relevant_recall_is_one_follow_up(self) -> None:
        h = Harness()
        h.app.run_turn("q")
        h.clock.advance(1.0)
        h.spawn.land()
        assert h.spoken[-1:] == [FOLLOW_UP]
        follow = h.requests[-1]
        assert follow.purpose == PURPOSE_FOLLOW_UP
        assert follow.memory == MEMORY
        assert follow.spoken == ("First one.", "First two.", "First three.")
        _assert_exactly_one(h, LANDED_FOLLOW_UP)

    def test_below_the_threshold_it_is_dropped_and_silent(self) -> None:
        h = Harness(recalled=Recalled(rendered=MEMORY, relevance=0.1))
        h.app.run_turn("q")
        before = list(h.spoken)
        h.spawn.land()
        assert h.spoken == before
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_BELOW_THRESHOLD: 1}

    def test_exactly_at_the_threshold_it_clears(self) -> None:
        h = Harness(recalled=Recalled(rendered=MEMORY, relevance=THRESHOLD))
        h.app.run_turn("q")
        h.spawn.land()
        _assert_exactly_one(h, LANDED_FOLLOW_UP)

    def test_no_relevance_score_never_clears_the_threshold(self) -> None:
        h = Harness(recalled=Recalled(rendered=MEMORY, relevance=None))
        h.app.run_turn("q")
        h.spawn.land()
        assert h.dropped_reasons() == {DROP_BELOW_THRESHOLD: 1}

    def test_while_the_operator_holds_the_floor_it_is_dropped_and_silent(self) -> None:
        h = Harness()
        h.app.run_turn("q")
        before = list(h.spoken)
        h.floor = True  # a speech_started arrived
        h.spawn.land()
        assert h.spoken == before
        assert len(h.requests) == 1  # not even composed
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_FLOOR_HELD: 1}

    def test_after_the_window_it_is_dropped_and_silent(self) -> None:
        h = Harness()
        h.app.run_turn("q")
        before = list(h.spoken)
        h.clock.advance(WINDOW_S + 0.01)
        h.spawn.land()
        assert h.spoken == before
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_OUTSIDE_WINDOW: 1}

    def test_the_window_is_measured_from_the_end_of_the_reply(self) -> None:
        h = Harness()
        h.on_speak[3] = lambda: h.clock.advance(WINDOW_S * 3)  # a long reply
        h.app.run_turn("q")
        h.clock.advance(WINDOW_S - 0.5)
        h.spawn.land()
        _assert_exactly_one(h, LANDED_FOLLOW_UP)

    def test_with_no_window_configured_follow_ups_are_off(self) -> None:
        """The window is a parameter derived from measurement, never a guess here."""
        assert RecallEventsConfig().follow_up_window_s is None
        assert RecallEventsConfig().follow_up_threshold is None
        h = Harness(window=None)
        h.app.run_turn("q")
        h.spawn.land()
        assert h.dropped_reasons() == {DROP_NO_WINDOW: 1}

    def test_with_no_threshold_configured_follow_ups_are_off(self) -> None:
        h = Harness(threshold=None)
        h.app.run_turn("q")
        h.spawn.land()
        assert h.dropped_reasons() == {DROP_NO_THRESHOLD: 1}

    def test_a_newer_turn_supersedes_the_follow_up(self) -> None:
        h = Harness()
        h.app.run_turn("first question")
        h.app.run_turn("second question")
        h.spawn.land()  # the FIRST turn's recall, late
        assert h.dropped_reasons() == {DROP_SUPERSEDED: 1}
        assert FOLLOW_UP not in h.spoken

    def test_a_recall_landing_during_the_last_sentence_takes_the_late_path(self) -> None:
        h = Harness()
        h.on_speak[3] = h.spawn.land  # lands while the final sentence is speaking
        h.app.run_turn("q")
        assert h.spoken == ["First one.", "First two.", "First three.", FOLLOW_UP]
        _assert_exactly_one(h, LANDED_FOLLOW_UP)

    def test_a_follow_up_whose_completion_is_empty_is_dropped_never_the_fallback(self) -> None:
        h = Harness(follow_up="")
        h.app.run_turn("q")
        before = list(h.spoken)
        h.spawn.land()
        assert h.spoken == before
        assert FALLBACK_TEXT not in h.spoken
        assert h.dropped_reasons() == {DROP_UNSPEAKABLE: 1}

    def test_the_floor_taken_mid_follow_up_stops_it(self) -> None:
        h = Harness(follow_up="One. Two. Three.")
        h.app.run_turn("q")
        h.on_speak[4] = lambda: setattr(h, "floor", True)
        h.spawn.land()
        assert h.spoken[3:] == ["One."]
        _assert_exactly_one(h, LANDED_FOLLOW_UP)

    def test_a_barge_in_mid_reply_sends_the_arrival_down_the_late_path(self) -> None:
        h = Harness()

        def barge() -> None:
            h.spawn.land()
            h.floor = True

        h.on_speak[1] = barge
        outcome = h.app.run_turn("q")
        assert h.spoken == ["First one."]
        assert outcome.interrupted is True
        _assert_exactly_one(h, LANDED_DROPPED)
        assert h.dropped_reasons() == {DROP_FLOOR_HELD: 1}

    def test_after_close_a_late_arrival_is_dropped(self) -> None:
        h = Harness()
        h.app.run_turn("q")
        h.app.close()
        h.spawn.land()
        assert h.dropped_reasons() == {DROP_CLOSED: 1}
        assert FOLLOW_UP not in h.spoken
