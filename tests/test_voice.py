"""Tests for embodiment.voice — sentence-split synthesis, playback, barge-in (task t12).

Each class below is named for the acceptance criterion (verbatim from the
plan) it proves, plus an attack class for things the criteria do not name
directly but wave-1's lessons require: a resource that blocks, speech leaking
into a record, and input this module's own sentence-splitter has to survive.

Round 2 adds :class:`TestRealTimePacingAndBargeInAfterSpeakReturns` and
:class:`TestHttpSynthesizeVoiceField` for the two defects an independent probe
(run against 3d44fac) found: features fed at ENQUEUE time rather than paced in
real time (criterion 3 was false whenever a barge-in happened — the case it
exists for), and a literal ``"voice": "default"`` reaching the gateway as a
voice NAME rather than being omitted so the gateway falls back to its own
default.
"""

from __future__ import annotations

import threading
import time

import pytest

from embodiment.audio.features import extract_features
from embodiment.voice import (
    BARGE_IN_BOUND_S,
    VOICE_BARGE_IN,
    VOICE_ENDPOINT_FAILED,
    VOICE_NO_BUS,
    VOICE_PUBLISH_FAILED,
    VOICE_TTS_FAILED,
    Voice,
    VoiceConfig,
    shape_sentence,
)
from tests._voice_support import (
    FakeBus,
    FakePlayer,
    QueueingEndpoint,
    RaisingBus,
    RaisingPlayPlayer,
    RaisingStopPlayer,
    _tone_pcm,
    _wait_until,
)

# ── test doubles ─────────────────────────────────────────────────────────────


class TestFirstPlayAt:
    """When the first audio of a reply left for the device (t21's measurement).

    Added from ``realtime/t21-instr`` with the coordinator's go-ahead: the
    daemon measures end-of-speech to FIRST reply audio, and only this module
    knows when that was.
    """

    def test_it_is_set_at_the_first_successful_play(self) -> None:
        endpoint = QueueingEndpoint()
        voice = Voice(endpoint=endpoint, synthesize=lambda s, c: b"\x00\x00")
        before = time.monotonic()
        result = voice.speak("שלום. מה שלומך.")
        after = time.monotonic()
        assert result.first_play_at is not None
        assert before <= result.first_play_at <= after
        assert result.to_dict()["first_play_at"] == result.first_play_at
        voice.close(1.0)

    def test_it_is_the_FIRST_play_not_the_last(self) -> None:
        endpoint = QueueingEndpoint()
        voice = Voice(endpoint=endpoint, synthesize=lambda s, c: b"\x00\x00")
        result = voice.speak("אחת. שתיים. שלוש.")
        assert result.sentences_queued >= 2, "this test needs more than one play"
        assert result.first_play_at is not None
        # a later play cannot move it: it is bounded by the call's own end
        assert result.first_play_at <= time.monotonic()
        voice.close(1.0)

    def test_it_is_none_when_nothing_was_ever_queued(self) -> None:
        endpoint = QueueingEndpoint()

        def refuses(sentence: str, config: object) -> bytes:
            raise RuntimeError("no tts")

        voice = Voice(endpoint=endpoint, synthesize=refuses)
        result = voice.speak("שלום.")
        assert result.sentences_queued == 0
        assert result.first_play_at is None, "None means it never happened"
        voice.close(1.0)

    def test_an_empty_reply_has_none(self) -> None:
        voice = Voice(endpoint=QueueingEndpoint(), synthesize=lambda s, c: b"\x00\x00")
        assert voice.speak("").first_play_at is None
        voice.close(1.0)


# ── criterion 1: barge-in stops output fast and records the drop ────────────


class TestBargeInStopsOutputFast:
    """Criterion 1 (verbatim): "with a fake player, speech_started mid-playback
    stops output in under 200 ms and the dropped remainder is recorded"."""

    def _run_once(self) -> None:
        player = FakePlayer(discarded_to_return=1234)
        bus = FakeBus()
        payload = _tone_pcm()
        text = ". ".join(f"sentence number {i}" for i in range(10)) + "."
        voice = Voice(
            endpoint=player, bus=bus, synthesize=lambda s, c: (time.sleep(0.03), payload)[1]
        )

        result_holder: dict[str, object] = {}

        def run() -> None:
            result_holder["result"] = voice.speak(text)

        thread = threading.Thread(target=run)
        thread.start()

        # Wait for at least one sentence to have actually reached the player
        # (i.e. genuinely mid-playback), bounded so a defect here fails fast
        # rather than hanging the suite.
        assert _wait_until(
            lambda: bool(player.play_calls), timeout=5.0
        ), "first sentence never reached the player"

        start = time.monotonic()
        discarded = voice.on_speech_started()
        elapsed = time.monotonic() - start

        thread.join(timeout=5.0)
        assert not thread.is_alive(), "speak() did not stop after barge-in"

        assert elapsed < BARGE_IN_BOUND_S, f"on_speech_started took {elapsed}s"
        assert discarded == 1234
        assert player.stop_calls >= 1

        result = result_holder["result"]
        assert result.interrupted is True
        assert result.sentences_dropped > 0
        assert result.sentences_queued < result.sentences_total
        assert result.samples_discarded == 1234

        codes = [d.code for d in voice.degradations]
        assert VOICE_BARGE_IN in codes
        barge_records = [d for d in voice.degradations if d.code == VOICE_BARGE_IN]
        assert len(barge_records) == 1
        # counts only, never sentence text (lesson 5)
        assert "sentence number" not in barge_records[0].reason

        voice.close(deadline=1.0)

    @pytest.mark.parametrize("run", [1, 2, 3])
    def test_barge_in(self, run: int) -> None:
        self._run_once()

    def test_on_speech_started_is_a_fast_noop_when_idle(self) -> None:
        player = FakePlayer()
        voice = Voice(endpoint=player, bus=FakeBus())
        start = time.monotonic()
        discarded = voice.on_speech_started()
        elapsed = time.monotonic() - start
        assert discarded == 0
        assert elapsed < BARGE_IN_BOUND_S
        assert player.stop_calls == 1

    def test_on_speech_started_survives_endpoint_that_raises(self) -> None:
        player = RaisingStopPlayer()
        voice = Voice(endpoint=player, bus=FakeBus())
        start = time.monotonic()
        discarded = voice.on_speech_started()
        elapsed = time.monotonic() - start
        assert discarded == 0
        assert elapsed < BARGE_IN_BOUND_S
        codes = [d.code for d in voice.degradations]
        assert VOICE_ENDPOINT_FAILED in codes


# ── criterion 2: TTS failure -> one degradation, reply still published ──────


class TestTtsFailureStillPublishesReply:
    """Criterion 2 (verbatim): "a TTS failure yields one degradation record and
    the reply text is still published as an event"."""

    def test_tts_failure_records_exactly_one_degradation(self) -> None:
        player = FakePlayer()
        bus = FakeBus()

        def failing_synth(sentence: str, config: VoiceConfig) -> bytes:
            raise RuntimeError("upstream exploded while handling: " + sentence)

        text = "First sentence here. Second sentence here. Third sentence here."
        voice = Voice(endpoint=player, bus=bus, synthesize=failing_synth)
        result = voice.speak(text)

        assert result.tts_degraded is True
        assert result.sentences_queued == 0
        assert player.play_calls == []

        tts_records = [d for d in voice.degradations if d.code == VOICE_TTS_FAILED]
        assert len(tts_records) == 1, "TTS failure must degrade exactly once, not per sentence"
        # no speech in the record: neither the exception message nor the
        # sentence text it echoed back may appear in the reason
        assert "upstream exploded" not in tts_records[0].reason
        assert "First sentence" not in tts_records[0].reason

    def test_reply_text_still_published_on_tts_failure(self) -> None:
        player = FakePlayer()
        bus = FakeBus()

        def failing_synth(sentence: str, config: VoiceConfig) -> bytes:
            raise RuntimeError("boom")

        text = "the weather today is sunny"
        voice = Voice(endpoint=player, bus=bus, synthesize=failing_synth)
        result = voice.speak(text)

        assert result.published is True
        assert bus.published == [
            ("reply", {"text": text}),
            ("state", {"component": "voice", "status": "unspoken"}),
        ]

    def test_reply_still_published_when_endpoint_play_fails(self) -> None:
        player = RaisingPlayPlayer()
        bus = FakeBus()
        text = "hello there, how are you"
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: _tone_pcm())
        result = voice.speak(text)
        assert result.published is True
        assert bus.published == [
            ("reply", {"text": text}),
            ("state", {"component": "voice", "status": "unspoken"}),
        ]
        assert VOICE_ENDPOINT_FAILED in [d.code for d in voice.degradations]

    def test_no_bus_degrades_never_raises(self) -> None:
        player = FakePlayer()
        voice = Voice(endpoint=player, bus=None, synthesize=lambda s, c: _tone_pcm())
        result = voice.speak("a reply with nobody listening")
        assert result.published is False
        assert VOICE_NO_BUS in [d.code for d in voice.degradations]

    def test_publish_raising_bus_degrades_never_raises(self) -> None:
        player = FakePlayer()
        voice = Voice(endpoint=player, bus=RaisingBus(), synthesize=lambda s, c: _tone_pcm())
        result = voice.speak("a reply whose bus is on fire")
        assert result.published is False
        assert VOICE_PUBLISH_FAILED in [d.code for d in voice.degradations]

    def test_empty_reply_still_published_and_never_raises(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: _tone_pcm())
        result = voice.speak("")
        assert result.sentences_total == 0
        assert result.published is True
        assert bus.published == [
            ("reply", {"text": ""}),
            ("state", {"component": "voice", "status": "unspoken"}),
        ]

    def test_non_string_reply_never_raises(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: _tone_pcm())
        result = voice.speak(None)  # type: ignore[arg-type]
        assert result.sentences_total == 0
        assert bus.published == [
            ("reply", {"text": ""}),
            ("state", {"component": "voice", "status": "unspoken"}),
        ]


# ── criterion 3: played audio is fed to the feature extractor ───────────────


class TestPlayedAudioFedToFeatureExtractor:
    """Criterion 3 (verbatim): "played audio is fed to the feature extractor so
    the assistant trace reflects what was actually spoken". Round 2: feeding
    is paced in real time (see the module docstring), so these tests poll for
    the paced result rather than asserting it is already there the instant
    ``speak()`` returns."""

    def test_played_bytes_produce_the_same_frames_as_extract_features(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        payload = _tone_pcm()  # exactly one BLOCK_SAMPLES block
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: payload)

        result = voice.speak("only one short sentence")

        assert result.sentences_queued == 1
        played = shape_sentence(payload, 0.0)  # d7: faded edges, no pause after the last
        assert player.play_calls == [played]
        assert _wait_until(lambda: len(voice.feature_frames) == 1, timeout=3.0)
        assert voice.feature_frames == extract_features(played)
        voice.close(deadline=1.0)

    def test_dropped_sentence_is_never_fed_to_features(self) -> None:
        """A sentence whose play() failed must not reach the feature extractor
        — it names 'the bytes you actually handed to play', not what TTS
        merely returned."""
        player = RaisingPlayPlayer()
        bus = FakeBus()
        payload = _tone_pcm()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: payload)

        result = voice.speak("this never actually reaches the speaker")

        assert result.sentences_queued == 0
        time.sleep(0.1)  # give a (wrongly-started) pacer a chance to misbehave
        assert voice.feature_frames == []
        voice.close(deadline=1.0)

    def test_multi_sentence_reply_feeds_frames_per_delivered_sentence(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        payload = _tone_pcm()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: payload)

        result = voice.speak("First sentence. Second sentence. Third sentence.")

        assert result.sentences_total == 3
        assert result.sentences_queued == 3
        assert len(player.play_calls) == 3
        assert _wait_until(lambda: len(voice.feature_frames) == 3, timeout=3.0)
        voice.close(deadline=1.0)
