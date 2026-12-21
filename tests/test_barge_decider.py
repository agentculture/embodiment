"""The barge-in decider: pause at once, decide on the transcript, resume or stop (2026-12-21).

Measured on the live unit from a phone: 66 segments transcribed to nothing against 20 real
ones, and long replies cut by onsets no utterance followed. With the switch on, an onset
while Gwen speaks pauses her; the decider says whether the person is speaking to her.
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


class TestPauseThenDecide:
    def test_an_onset_pauses_and_holds_the_turn(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        assert rig.endpoint.paused == 1
        assert rig.stops() == 0
        assert rig.app.status()["turns"]["superseded"] == 0
        assert [delay for delay, _ in rig.timers] == [barge_module.ONSET_BOUND_S]
        status = rig.status()
        assert (status["onsets_while_speaking"], status["pauses"]) == (1, 1)

    def test_an_empty_transcript_resumes_her_and_keeps_a_record(self, harness: Any) -> None:
        decider = FakeDecider()
        rig = Rig(harness, decider=decider)
        rig.onset()
        rig.stopped()
        rig.transcript("")
        assert (rig.endpoint.resumed, rig.stops()) == (1, 0)
        assert decider.states == []
        status = rig.status()
        assert status["resumes_after_empty"] == 1
        assert status["dropped"] == 1
        assert status["dropped_recent"][0]["why"] == "empty"
        assert status["onset_to_decision_ms"]["last"] is not None
        assert rig.app.status()["transcripts"]["empty_commits"] == 1
        assert [row["barge"]["why"] for row in rig.heard_rows()] == ["empty"]

    def test_words_not_for_her_resume_and_never_become_a_turn(self, harness: Any) -> None:
        decider = FakeDecider(probability=0.2)
        rig = Rig(harness, decider=decider)
        rig.onset()
        rig.stopped()
        rig.transcript("pass the salt")
        assert (rig.endpoint.resumed, rig.stops()) == (1, 0)
        assert len(decider.states) == 1
        assert json.dumps(REPLY, ensure_ascii=False) in decider.states[0]
        assert json.dumps("pass the salt") in decider.states[0]
        assert list(decider.questions[0]) == [barge_module.ADDRESSED]
        status = rig.status()
        assert (status["decided_not_for_her"], status["resumes_after_decision"]) == (1, 1)
        assert status["last_probabilities"] == [0.2]
        rows = rig.heard_rows()
        assert [(r["text"], r["barge"]["why"]) for r in rows] == [("pass the salt", "not-for-her")]
        assert rows[0]["barge"]["probability"] == 0.2
        assert not rig.wait_turns(1, timeout=0.5)
        assert rig.app.status()["transcripts"]["received"] == 0  # never queued as a turn

    def test_words_for_her_stop_her_and_become_a_turn(self, harness: Any) -> None:
        decider = FakeDecider(probability=0.9)
        rig = Rig(harness, decider=decider)
        rig.onset()
        rig.stopped()
        rig.transcript("wait, which day")
        assert rig.stops() >= 1
        assert rig.endpoint.resumed == 0
        assert rig.wait_turns(1)
        status = rig.status()
        assert (status["decided_barge_in"], status["dropped"]) == (1, 0)
        assert status["last_probabilities"] == [0.9]
        assert rig.heard_rows() == []

    def test_the_threshold_itself_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=barge_module.BARGE_THRESHOLD))
        rig.onset()
        rig.transcript("hey")
        assert rig.status()["decided_barge_in"] == 1


class TestTheSafeDirection:
    def test_a_decider_that_times_out_is_a_barge_in_and_is_recorded(self, harness: Any) -> None:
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

    def test_a_decider_that_raises_is_a_barge_in_and_nothing_raises(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(raises=True))
        rig.onset()
        rig.transcript("stop")
        assert rig.stops() >= 1
        assert rig.status()["failures_by_code"] == {"decider-bad-answer": 1}

    def test_no_stop_inside_the_onset_bound_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.timers[0][1]()  # the onset bound runs out
        assert rig.stops() >= 1
        assert rig.status()["bound_expiries"] == 1

    def test_no_transcript_inside_its_bound_is_a_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset()
        rig.stopped()
        onset_bound, transcript_bound = rig.timers
        assert transcript_bound[0] == barge_module.TRANSCRIPT_BOUND_S
        onset_bound[1]()  # stale: the stop came in time
        assert rig.stops() == 0
        transcript_bound[1]()
        assert rig.stops() >= 1
        assert rig.status()["bound_expiries"] == 1

    def test_a_bound_after_the_transcript_does_nothing(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset()
        rig.transcript("hm")
        for _, job in rig.timers:
            job()
        assert rig.stops() == 0
        assert rig.status()["bound_expiries"] == 0

    def test_a_pause_that_fails_is_recorded_and_nothing_raises(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.endpoint.fail_pause = True
        rig.onset()
        rig.transcript("hm")
        assert "app-turn-failed" in rig.h.ledger_codes()


class TestRepeatedOnsets:
    def test_after_a_resume_the_same_reply_is_not_paused_again(self, harness: Any) -> None:
        decider = FakeDecider(probability=0.1)
        rig = Rig(harness, decider=decider)
        rig.onset("i1")
        rig.transcript("", item="i1")
        rig.onset("i2")
        assert rig.endpoint.paused == 1
        rig.transcript("hm hm", item="i2")
        assert len(decider.states) == 1  # still decided
        assert (rig.endpoint.resumed, rig.stops()) == (1, 0)
        decider.probability = 0.8
        rig.onset("i3")
        rig.transcript("Gwen, stop", item="i3")
        assert rig.endpoint.paused == 1
        assert rig.stops() >= 1

    def test_a_new_reply_may_pause_again(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset("i1")
        rig.transcript("", item="i1")
        rig.app.run_turn("and tomorrow")
        rig.onset("i2")
        assert rig.endpoint.paused == 2

    def test_two_segments_resume_only_when_both_are_settled(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider(probability=0.1))
        rig.onset("i1")
        rig.onset("i2")
        assert rig.endpoint.paused == 1
        rig.transcript("", item="i1")
        assert rig.endpoint.resumed == 0
        rig.transcript("mm", item="i2")
        assert rig.endpoint.resumed == 1


class TestWhereItDoesNotApply:
    def test_not_speaking_is_todays_barge_in(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.endpoint.stop_playback()
        rig.stops_before = rig.endpoint.stopped_playback
        rig.onset()
        assert rig.endpoint.paused == 0
        assert rig.status()["onsets_while_speaking"] == 0
        assert rig.timers == []

    def test_an_endpoint_that_cannot_pause_keeps_todays_stop(self, harness: Any) -> None:
        from tests._daemon_app_support_fakes import FakeEndpoint

        rig = Rig(harness, decider=FakeDecider(), endpoint=FakeEndpoint(name="host"))
        rig.onset()
        assert rig.stops() == 1
        assert rig.status()["onsets_not_pausable"] == 1
        assert rig.timers == []

    def test_a_transcript_for_a_segment_not_held_is_an_ordinary_turn(self, harness: Any) -> None:
        decider = FakeDecider()
        rig = Rig(harness, decider=decider)
        rig.transcript("hello there", item="other")
        assert rig.wait_turns(1)
        assert decider.states == []


class TestDroppedSegmentsAreKeptBounded:
    def test_the_dropped_list_is_bounded_and_links_the_audio(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        total = barge_module.DROPPED_SHOWN + 4
        for i in range(total):
            item = f"i{i}"
            rig.app._barge_hold = None
            rig.app._barge_no_pause_serial = -1
            rig.onset(item)
            kept = {"recording": {"sha256": f"{i:064x}"}} if i % 2 == 0 else None
            event = type("E", (), {"item_id": item, "text": ""})()
            assert rig.app._barge_transcript(event, kept) is True
        status = rig.status()
        assert status["dropped"] == total
        assert len(status["dropped_recent"]) == barge_module.DROPPED_SHOWN
        assert status["dropped_with_audio"] == total // 2
        assert status["dropped_recent"][-1]["recording"] is None
        assert status["dropped_recent"][-2]["recording"] == f"{total - 2:064x}"

    def test_the_audio_of_a_dropped_segment_is_the_kept_utterance(self, harness: Any) -> None:
        rig = Rig(harness, decider=FakeDecider())
        rig.onset("i1")
        with rig.app._lock:
            rig.app._utterance_kept["i1"] = {"recording": {"sha256": "ab" * 32}, "witnessed": 1.0}
        rig.transcript("", item="i1")
        assert rig.status()["dropped_recent"][0]["recording"] == "ab" * 32
        assert rig.heard_rows()[0]["barge"]["recording"] == "ab" * 32
