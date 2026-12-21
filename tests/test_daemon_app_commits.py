"""Empty commits, superseded turns, the clock line, frames before the session."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support import silent_pcm
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEndpoint

harness = _support.harness


class TestEmptyCommits:
    """An empty commit is the segmenter working, not a fault (round 4).

    Measured on the rig: 15 VAD commits in 60 s of the operator speaking,
    7 of them with an empty transcript. At that rate a ledger record each
    would bury the real faults under the sound of a quiet room.
    """

    def test_an_empty_commit_is_counted_and_published_never_recorded(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.clear()
        for _ in range(7):
            assert h.app.submit_transcript("") is False

        assert h.ledger_codes() == [] or "app-transcript-empty" not in h.ledger_codes()
        assert h.events("degradation") == []
        transcripts = h.app.status()["transcripts"]
        assert transcripts["empty_commits"] == 7
        assert transcripts["received"] == 0
        states = [e for e in h.events("state") if e.data.get("status") == "empty-commit"]
        assert len(states) == 7
        assert states[-1].data == {
            "component": "ears",
            "status": "empty-commit",
            "empty_commits": 7,
            "transcripts": 0,
        }

    def test_an_empty_commit_never_takes_a_queue_slot(self, harness: Any) -> None:
        """Seven a minute must not be able to displace a real utterance."""
        h = harness(config=AppConfig(turn_queue_size=2, poll_interval_s=0.01))
        for _ in range(50):
            h.app.submit_transcript("   \u2028\u0085  ")
        assert h.app.status()["turns"]["queued"] == 0
        assert h.app.submit_transcript(SPEECH) is True
        assert h.app.status()["turns"]["queued"] == 1
        assert app_module.APP_TURN_QUEUE_FULL not in h.ledger_codes()

    def test_whitespace_separators_count_as_empty(self, harness: Any) -> None:
        """The separators ``splitlines`` honours are a quiet room, not speech."""
        for text in ("", "   ", "\u2028", "\u2029", "\u0085", "\r\n", "\t"):
            assert app_module.classify_transcript(text) == app_module.TRANSCRIPT_EMPTY
        assert app_module.classify_transcript("\x00") == app_module.TRANSCRIPT_SPEECH
        assert app_module.classify_transcript(SPEECH) == app_module.TRANSCRIPT_SPEECH
        for value in (None, 17, b"bytes", {"a": 1}):
            assert app_module.classify_transcript(value) == app_module.TRANSCRIPT_NOT_TEXT

    def test_a_transcript_that_is_not_text_is_still_a_degradation(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.clear()
        assert h.app.submit_transcript(b"pcm bytes") is False
        assert app_module.APP_TRANSCRIPT_NOT_TEXT in h.ledger_codes()
        published = [e.data["code"] for e in h.events("degradation")]
        assert app_module.APP_TRANSCRIPT_NOT_TEXT in published
        assert h.app.status()["transcripts"]["not_text"] == 1

    def test_an_empty_commit_from_the_ear_starts_no_turn(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.ears.emit(wire.TranscriptionCompleted(text="", item_id="i1"))
        h.ears.emit(wire.TranscriptionCompleted(text=SPEECH, item_id="i2"))
        deadline = time.monotonic() + 15.0
        while h.app.status()["turns"]["completed"] < 1:
            assert time.monotonic() < deadline, "the real utterance never ran"
            time.sleep(0.02)
        time.sleep(0.2)
        status = h.app.status()
        assert status["turns"]["completed"] == 1, "the empty commit started a turn"
        assert status["transcripts"]["empty_commits"] == 1
        assert status["transcripts"]["received"] == 1

    def test_a_queued_transcript_is_counted_exactly_once(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.ears.emit(wire.TranscriptionCompleted(text=SPEECH, item_id="i1"))
        deadline = time.monotonic() + 15.0
        while h.app.status()["turns"]["completed"] < 1:
            assert time.monotonic() < deadline, "no turn ran"
            time.sleep(0.02)
        assert h.app.status()["transcripts"]["received"] == 1

    def test_the_counts_survive_a_status_probe_and_are_json_safe(self, harness: Any) -> None:
        h = harness()
        h.app.submit_transcript("")
        h.app.submit_transcript(None)
        blob = json.loads(json.dumps(h.app.status(), ensure_ascii=False))
        assert blob["transcripts"] == {"received": 0, "empty_commits": 1, "not_text": 1}


class TestSupersededTurns:
    """Live: barge in, she starts thinking, barge in again — and she talks over you.

    The second ``speech_started`` had nothing to stop, because nothing was
    playing yet; the reply then arrived and played over the operator.
    """

    def test_a_barge_in_while_thinking_drops_the_reply(self, harness: Any) -> None:
        released = threading.Event()
        arrived = threading.Event()

        def slow_senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            arrived.set()
            released.wait(timeout=10)
            return ModelResponse(content=REPLY)

        endpoint = FakeEndpoint()
        h = harness(complete=slow_senses, endpoints=lambda: endpoint)
        h.app.start()
        played_before = len(endpoint.played)
        h.clear()

        thread = threading.Thread(target=lambda: h.app.run_turn(SPEECH), daemon=True)
        thread.start()
        assert arrived.wait(timeout=10), "the turn never reached senses"

        h.app._barge_in()  # the operator starts speaking again, mid-thought
        released.set()
        thread.join(timeout=10)

        assert len(endpoint.played) == played_before, "the superseded reply was spoken"
        status = h.app.status()
        assert status["turns"]["superseded"] == 1
        assert status["turns"]["completed"] == 1
        replies = h.events("reply")
        assert [e.data["text"] for e in replies] == [REPLY]
        assert replies[0].data["superseded"] is True
        states = [e for e in h.events("state") if e.data.get("status") == "superseded"]
        assert len(states) == 1
        assert states[0].data["component"] == "turn"

    def test_a_turn_nobody_interrupted_is_spoken_normally(self, harness: Any) -> None:
        endpoint = FakeEndpoint()
        h = harness(endpoints=lambda: endpoint)
        h.app.start()
        played_before = len(endpoint.played)
        h.clear()

        h.app.run_turn(SPEECH)

        assert len(endpoint.played) > played_before
        assert h.app.status()["turns"]["superseded"] == 0
        replies = h.events("reply")
        assert replies
        assert replies[0].data.get("superseded") is not True

    def test_speech_started_between_submit_and_the_reply_wins(self, harness: Any) -> None:
        """The race, pinned: whoever wins, no reply may START after it was seen."""
        endpoint = FakeEndpoint()
        seen = threading.Event()

        def racing_senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            # speech_started lands in the same breath as the reply
            h.app._on_event(wire.SpeechStarted(item_id="i2"))
            seen.set()
            return ModelResponse(content=REPLY)

        h = harness(complete=racing_senses, endpoints=lambda: endpoint)
        h.app.start()
        played_before = len(endpoint.played)

        h.app.run_turn(SPEECH)

        assert seen.is_set()
        assert len(endpoint.played) == played_before, "a reply started after speech_started"
        assert h.app.status()["turns"]["superseded"] == 1

    def test_the_next_turn_is_not_superseded_by_the_last_barge_in(self, harness: Any) -> None:
        """The mark is per turn, so one barge-in cannot mute the conversation."""
        endpoint = FakeEndpoint()
        h = harness(endpoints=lambda: endpoint)
        h.app.start()
        h.app._barge_in()
        h.app.run_turn(SPEECH)
        played_after_first = len(endpoint.played)
        h.app.run_turn(SPEECH)

        assert len(endpoint.played) > played_after_first
        assert h.app.status()["turns"]["superseded"] == 0

    def test_a_barge_in_with_no_turn_in_flight_supersedes_nothing(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.app._barge_in()
        h.app._barge_in()
        assert h.app.status()["turns"]["superseded"] == 0


class TestTheClockLine:
    """d8: the prompt carries the current local time in one fixed shape.

    Recalled records render ``recorded=<UTC ISO>``; without a clock the model
    cannot relate that to now. The line says what time it is, never who is
    speaking, so absent-identity byte-identity is untouched.
    """

    FROZEN = datetime(2026, 9, 22, 18, 40, 7, tzinfo=app_module.CLOCK_ZONE)

    def test_the_line_has_the_documented_shape(self) -> None:
        line = app_module.clock_line(self.FROZEN)
        assert line == "השעה עכשיו: 2026-09-22 18:40 (יום שלישי)"
        assert re.fullmatch(app_module.CLOCK_LINE_PATTERN, line)

    @pytest.mark.parametrize(
        "day,name",
        [
            (20, "יום ראשון"),
            (21, "יום שני"),
            (22, "יום שלישי"),
            (23, "יום רביעי"),
            (24, "יום חמישי"),
            (25, "יום שישי"),
            (26, "שבת"),
        ],
    )
    def test_every_weekday_is_named_in_hebrew(self, day: int, name: str) -> None:
        moment = datetime(2026, 9, day, 9, 0, tzinfo=app_module.CLOCK_ZONE)
        assert app_module.clock_line(moment).endswith(f"({name})")

    def test_a_utc_moment_is_shown_in_local_time(self) -> None:
        moment = datetime(2026, 9, 22, 15, 40, tzinfo=timezone.utc)
        assert "2026-09-22 18:40" in app_module.clock_line(moment)

    def test_the_prompt_carries_the_frozen_clock(self, harness: Any) -> None:
        seen: list[str] = []

        def senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            seen.append(messages[0]["content"])
            return ModelResponse(content=REPLY)

        h = harness(complete=senses, now=lambda: self.FROZEN)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        assert seen
        assert "השעה עכשיו: 2026-09-22 18:40 (יום שלישי)" in seen[0]
        # the clock comes right after the base prompt, before any tool text
        base_end = seen[0].index(app_module.SYSTEM_PROMPT) + len(app_module.SYSTEM_PROMPT)
        assert seen[0].index("השעה עכשיו:") > base_end
        assert seen[0].index("השעה עכשיו:") < seen[0].index(app_module.REMEMBER_TOOL_PROMPT)

    def test_a_clock_that_fails_degrades_to_no_line(self, harness: Any) -> None:
        seen: list[str] = []

        def senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            seen.append(messages[0]["content"])
            return ModelResponse(content=REPLY)

        def broken() -> datetime:
            raise RuntimeError("no clock")

        h = harness(complete=senses, now=broken)
        h.app.attach_ear("host", FakeEndpoint())
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert seen
        assert "השעה עכשיו:" not in seen[0]
        assert app_module.APP_CLOCK_FAILED in h.ledger_codes()

    def test_status_reports_the_zone(self, harness: Any) -> None:
        h = harness()
        clock = h.app.status()["clock"]
        assert clock["zone"] == app_module.CLOCK_ZONE_NAME
        assert isinstance(clock["zone_available"], bool)


class TestFramesBeforeTheSession:
    """Live finding B: app-capture-failed x3 at start, right after the warm-up."""

    def test_a_frame_during_start_capture_finds_a_session(self, harness: Any) -> None:
        """The endpoint's capture thread is live the moment start_capture returns.

        Measured live on the restart: three ``app-capture-failed`` records
        carrying an ``AttributeError`` whose message is 47 characters — which
        is exactly ``'NoneType' object has no attribute 'send_audio'``. The
        ears client was built AFTER capture started, so the first frames had
        nowhere to go.
        """

        class EagerEndpoint(FakeEndpoint):
            def start_capture(self, on_frame: Any) -> None:
                super().start_capture(on_frame)
                for _ in range(3):  # a real capture thread is already running
                    on_frame(silent_pcm())

        h = harness()
        h.app.attach_ear("host", EagerEndpoint())

        assert app_module.APP_CAPTURE_FAILED not in h.ledger_codes()
        assert len(h.ears.sent) == 3, "the first frames were dropped"
        assert h.app.status()["audio"]["frames_forwarded"] == 3

    def test_a_frame_with_no_session_is_named_and_counted(self, harness: Any) -> None:
        """Belt and braces: a factory that fails leaves no session at all."""

        def refusing_factory(rate: int) -> Any:
            raise RuntimeError("no gateway client")

        h = harness(ears_factory=refusing_factory)
        endpoint = FakeEndpoint()
        h.app.attach_ear("host", endpoint)
        endpoint.on_frame(silent_pcm())

        assert app_module.APP_FRAMES_NO_SESSION in h.ledger_codes()
        assert h.app.status()["audio"]["frames_dropped_no_session"] == 1
        assert app_module.APP_CAPTURE_FAILED not in h.ledger_codes()
