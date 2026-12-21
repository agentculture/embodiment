"""The barge-in decider: track an onset, decide on its transcript, pause only for sustained
speech (the owner, 2026-12-21: "Gwen shouldn't pause or in a noisy area she would be
impossible to speak" [to]).

Measured on the live unit from a phone: 66 segments transcribed to nothing against 20 real
ones, long replies cut by onsets no utterance followed, and 6 turns superseded in a session.
"""

from __future__ import annotations

import json
from typing import Any

from embodiment.daemon import barge_decider as barge_module
from embodiment.decider import DECIDER_NOT_CONFIGURED, DECIDER_TIMEOUT
from tests import _daemon_app_support as _support
from tests._barge_decider_support import FakeDecider, Rig
from tests._daemon_app_support_fakes import REPLY

harness = _support.harness
ONSET, SPEECH, TRANSCRIPT = (
    barge_module.ONSET_BOUND_S,
    barge_module.SPEECH_BOUND_S,
    barge_module.TRANSCRIPT_BOUND_S,
)


class TestSwitchOff:
    def test_off_an_onset_stops_her_at_once_and_asks_nothing(self, harness: Any) -> None:
        decider = FakeDecider(probability=0.0)
        rig = Rig(harness, on=False, decider=decider)
        rig.onset()
        assert rig.stops() == 1
        assert rig.endpoint.paused == 0
        rig.transcript("")
        rig.transcript("tell me more", item="i2")
        assert rig.wait_turns(1)
        assert decider.states == []
        status = rig.status()
        assert (status["enabled"], status["pauses"], status["dropped"]) == (False, 0, 0)
        assert status["dropped_recent"] == []
        assert rig.heard_rows() == []
        assert rig.timers == []

    def test_the_status_entry_names_the_switch(self, harness: Any) -> None:
        status = Rig(harness, on=False).status()
        assert status["switch"] == barge_module.ENV_BARGE_DECIDER
        assert status["turn_on_with"] == "EMBODIMENT_BARGE_DECIDER=on"
        assert status["default"] == "off"
        assert status["decider"] == "not-configured"
        json.dumps(status)


class TestAnOnsetChangesNothingAtOnce:
    def test_she_keeps_speaking_and_the_segment_is_tracked(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        assert (rig.endpoint.paused, rig.stops()) == (0, 0)
        assert rig.app.status()["turns"]["superseded"] == 0
        assert rig.armed() == [ONSET]
        status = rig.status()
        assert (status["onsets_while_speaking"], status["pauses"]) == (1, 0)

    def test_an_empty_transcript_does_nothing_and_keeps_a_count(self, harness: Any) -> None:
        decider = FakeDecider()
        rig = Rig(harness, decider=decider)
        rig.onset()
        rig.stopped()
        rig.transcript("")
        assert (rig.endpoint.paused, rig.endpoint.resumed, rig.stops()) == (0, 0, 0)
        assert decider.states == []
        status = rig.status()
        assert (status["dropped"], status["dropped_recent"][0]["why"]) == (1, "empty")
        assert status["onset_to_decision_ms"]["last"] is not None
        assert rig.app.status()["transcripts"]["empty_commits"] == 1
        assert rig.heard_rows() == []  # an empty segment is never written (review N6)

    def test_words_not_for_her_change_nothing_and_never_become_a_turn(self, harness: Any) -> None:
        decider = FakeDecider(probability=0.2)
        rig = Rig(harness, decider=decider)
        rig.onset()
        rig.stopped()
        rig.transcript("pass the salt")
        assert (rig.endpoint.resumed, rig.stops()) == (0, 0)
        assert json.dumps(REPLY, ensure_ascii=False) in decider.states[0]
        assert json.dumps("pass the salt") in decider.states[0]
        status = rig.status()
        assert (status["decided_not_for_her"], status["decided_while_speaking"]) == (1, 1)
        assert status["last_probabilities"] == [0.2]
        rows = rig.heard_rows()
        assert [(r["text"], r["barge"]["why"]) for r in rows] == [("pass the salt", "not-for-her")]
        assert not rig.wait_turns(1, timeout=0.5)

    def test_words_for_her_stop_her_and_become_a_turn(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.9))
        rig.onset()
        rig.stopped()
        rig.transcript("wait, which day")
        assert rig.stops() >= 1
        assert rig.wait_turns(1)
        status = rig.status()
        assert (status["decided_barge_in"], status["dropped"]) == (1, 0)
        assert rig.heard_rows() == []

    def test_the_threshold_itself_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=barge_module.BARGE_THRESHOLD))
        rig.onset()
        rig.transcript("hey")
        assert rig.status()["decided_barge_in"] == 1

    def test_the_segment_carries_its_own_end_of_speech(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.stopped()
        assert rig.app._pending_eos is None  # moved onto the segment (review N3)
        rig.transcript("")
        assert rig.app._pending_eos is None


class TestSustainedSpeechPauses:
    def test_no_stop_inside_the_onset_bound_pauses_her(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        assert rig.fire(ONSET) == 1
        assert (rig.endpoint.paused, rig.stops()) == (1, 0)
        assert rig.armed() == [SPEECH]
        assert rig.status()["pauses"] == 1
        assert not rig.app._barge_floor.is_set()

    def test_a_sustained_empty_segment_resumes_her(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.fire(ONSET)
        rig.stopped()
        rig.transcript("")
        assert (rig.endpoint.resumed, rig.stops()) == (1, 0)
        assert rig.status()["resumes_after_empty"] == 1
        assert rig.app._barge_floor.is_set()

    def test_sustained_words_not_for_her_resume_her(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset()
        rig.fire(ONSET)
        rig.stopped()
        rig.transcript("on the phone, yes")
        assert (rig.endpoint.resumed, rig.stops()) == (1, 0)
        status = rig.status()
        assert (status["resumes_after_decision"], status["decided_while_speaking"]) == (1, 0)

    def test_sustained_words_for_her_stop_her(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.9))
        rig.onset()
        rig.fire(ONSET)
        rig.stopped()
        rig.transcript("Gwen, hold on a second, I want to ask")
        assert rig.stops() >= 1
        assert rig.endpoint.resumed == 0
        assert rig.wait_turns(1)

    def test_no_stop_inside_the_speech_bound_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.fire(ONSET)
        rig.fire(SPEECH)
        assert rig.stops() >= 1
        assert rig.status()["bound_expiries"] == 1
        assert rig.app._barge_floor.is_set()

    def test_no_transcript_after_a_paused_stop_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.fire(ONSET)
        rig.stopped()
        rig.fire(SPEECH)  # stale: the stop came
        assert rig.stops() == 0
        rig.fire(TRANSCRIPT)
        assert rig.stops() >= 1
        assert rig.status()["bound_expiries"] == 1

    def test_no_transcript_while_she_kept_speaking_forgets_the_segment(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.stopped()
        rig.fire(TRANSCRIPT)
        assert rig.stops() == 0
        assert rig.status()["transcripts_missing"] == 1
        rig.fire(ONSET)  # stale
        assert rig.endpoint.paused == 0

    def test_a_bound_after_the_transcript_does_nothing(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset()
        rig.transcript("hm")
        for delay in (ONSET, SPEECH, TRANSCRIPT):
            rig.fire(delay)
        assert (rig.stops(), rig.endpoint.paused) == (0, 0)
        assert rig.status()["bound_expiries"] == 0


class TestRepeatedSegments:
    def test_after_a_resume_the_same_reply_is_not_paused_again(self, harness: Any) -> None:
        decider = FakeDecider(probability=0.1)
        rig = Rig(harness, decider=decider)
        rig.onset("i1")
        rig.fire(ONSET)
        rig.transcript("", item="i1")
        rig.onset("i2")
        rig.fire(ONSET)
        assert rig.endpoint.paused == 1
        rig.transcript("hm hm", item="i2")
        assert len(decider.states) == 1  # still decided
        decider.probability = 0.8
        rig.onset("i3")
        rig.fire(ONSET)
        rig.transcript("Gwen, stop", item="i3")
        assert rig.endpoint.paused == 1
        assert rig.stops() >= 1

    def test_a_new_reply_may_pause_again(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset("i1")
        rig.fire(ONSET)
        rig.transcript("", item="i1")
        rig.app.run_turn("and tomorrow")
        rig.onset("i2")
        rig.fire(ONSET)
        assert rig.endpoint.paused == 2

    def test_speech_with_no_voice_turn_is_a_new_reply_too(self, harness: Any) -> None:
        """Review S3: an arrival's or a follow-up's speech is its own reply."""
        rig = Rig(harness, decider=FakeDecider())
        rig.onset("i1")
        rig.fire(ONSET)
        rig.transcript("", item="i1")
        rig.app._barge_note_spoken("An arrival: the run finished.")  # this thread, no turn
        rig.onset("i2")
        rig.fire(ONSET)
        assert rig.endpoint.paused == 2
        with rig.app._lock:
            assert rig.app._barge_said_text() == "An arrival: the run finished."

    def test_two_segments_resume_only_when_both_are_settled(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset("i1")
        rig.onset("i2")
        rig.fire(ONSET)
        assert rig.endpoint.paused == 1
        rig.transcript("", item="i1")
        assert rig.endpoint.resumed == 0
        rig.transcript("mm", item="i2")
        assert rig.endpoint.resumed == 1

    def test_segments_with_no_item_id_do_not_collide(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset("")
        rig.onset("")
        assert len(rig.app._barge_hold.segments) == 2
        rig.transcript("", item="")
        rig.transcript("", item="")
        assert rig.app._barge_hold is None
        assert rig.status()["dropped"] == 2


class TestWhereItDoesNotApply:
    def test_silence_and_no_turn_is_todays_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.endpoint.stop_playback()
        rig.stops_before = rig.endpoint.stopped_playback
        rig.onset()
        assert rig.status()["onsets_while_speaking"] == 0
        assert rig.timers == []

    def test_an_endpoint_that_cannot_pause_keeps_todays_stop(self, harness: Any) -> None:
        from tests._daemon_app_support_fakes import FakeEndpoint

        rig = Rig(harness, decider=FakeDecider(), endpoint=FakeEndpoint(name="host"))
        rig.onset()
        assert rig.stops() == 1
        assert rig.status()["onsets_not_pausable"] == 1
        assert rig.timers == []

    def test_a_transcript_for_a_segment_not_tracked_is_an_ordinary_turn(self, harness: Any) -> None:
        decider = FakeDecider()
        rig = Rig(harness, decider=decider)
        rig.transcript("hello there", item="other")
        assert rig.wait_turns(1)
        assert decider.states == []


class TestTheDecisionNeverStrands:
    def test_a_decider_that_times_out_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(code=DECIDER_TIMEOUT))
        rig.onset()
        rig.transcript("stop")
        assert rig.stops() >= 1
        assert rig.wait_turns(1)
        assert rig.status()["failures_by_code"] == {DECIDER_TIMEOUT: 1}
        assert DECIDER_TIMEOUT in rig.h.ledger_codes()

    def test_no_decider_configured_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=None)
        rig.onset()
        rig.transcript("stop")
        assert rig.stops() >= 1
        assert rig.status()["failures_by_code"] == {DECIDER_NOT_CONFIGURED: 1}

    def test_an_answer_that_breaks_the_decision_is_a_barge_in(self, harness: Any) -> None:
        """Review: an exception after the ask left the segment deciding and her paused."""
        rig = Rig(harness, decider=FakeDecider(probability="not a number"))  # type: ignore
        rig.onset()
        rig.fire(ONSET)
        rig.stopped()
        rig.transcript("stop")
        assert rig.stops() >= 1
        assert rig.app._barge_hold is None
        assert rig.app._barge_floor.is_set()
        failures = rig.status()["failures_by_code"]
        assert failures == {barge_module.BARGE_DECISION_FAILED: 1}
        assert rig.wait_turns(1)
