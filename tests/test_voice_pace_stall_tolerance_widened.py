"""Part of the voice tests (split from test_voice.py)."""

from __future__ import annotations

import threading
import time
from dataclasses import FrozenInstanceError, replace
from typing import Optional

import pytest

import embodiment.voice as V
from embodiment.voice import (
    MAX_SENTENCE_CHARS,
    VOICE_TTS_MALFORMED,
    Voice,
    VoiceConfig,
    http_synthesize,
    pause_after,
    sentence_audio_cap,
    shape_sentence,
    speech_pieces,
    split_sentences,
    synthesize_pieces,
)
from tests._voice_support import (
    FakeBus,
    FakePlayer,
    QueueingEndpoint,
    _FakeOpener,
    _FakeResponse,
    _silence_pcm,
    _tone_pcm,
    _wait_until,
)


class TestPaceStallToleranceWidened:
    """Round 4, defect 4: a live daemon session measured false
    voice-pace-stalled records between sentences on a healthy run. The fix
    widens the tolerance to one sentence's synthesis budget
    (config.speech_deadline)."""

    def test_stall_limit_is_derived_from_speech_deadline(self) -> None:
        voice = Voice(endpoint=FakePlayer(), bus=FakeBus(), config=VoiceConfig(speech_deadline=4.0))
        # 4.0s / 0.02s per tick = 200 ticks, above the 100-tick floor.
        assert voice._pace_stall_limit_ticks() == 200  # noqa: SLF001 - testing the derivation

    def test_floor_applies_for_a_small_speech_deadline(self) -> None:
        from embodiment.voice import PACE_STALL_TICKS

        voice = Voice(endpoint=FakePlayer(), bus=FakeBus(), config=VoiceConfig(speech_deadline=0.1))
        assert voice._pace_stall_limit_ticks() == PACE_STALL_TICKS  # noqa: SLF001

    def test_playing_flickering_between_sentences_records_zero_stalls(self) -> None:
        """An endpoint whose ``playing`` flips False for a real gap between
        sentences (shorter than config.speech_deadline) must record NO
        voice-pace-stalled — this is exactly the false-positive the live
        daemon session hit."""

        class FlickeringEndpoint(FakePlayer):
            """playing reads False for a stretch after each play() call,
            simulating the writer having fully drained one sentence and not
            yet started the next."""

            def __init__(self) -> None:
                super().__init__()
                self._flip_at: Optional[float] = None

            def play(self, frames: bytes) -> None:
                super().play(frames)
                with self._lock:
                    self._flip_at = time.monotonic() + 0.15  # "still playing" window

            @property
            def playing(self) -> bool:
                with self._lock:
                    if self._flip_at is None:
                        return False
                    return time.monotonic() < self._flip_at

        endpoint = FlickeringEndpoint()
        bus = FakeBus()
        payload = _tone_pcm()
        # A generous speech_deadline: the "gap" a flickering endpoint
        # introduces here (tens of ms) is far under it.
        config = VoiceConfig(speech_deadline=5.0)
        voice = Voice(endpoint=endpoint, bus=bus, config=config, synthesize=lambda s, c: payload)

        voice.speak("First sentence. Second sentence. Third sentence.")
        # Give the pacer time to fully drain (each sentence is one short
        # block; the 150ms "still playing" window per sentence is generous
        # relative to the ~40ms two ticks need to drain one 800-sample block).
        assert _wait_until(lambda: len(voice.feature_frames) == 3, timeout=3.0)

        codes = [d.code for d in voice.degradations]
        assert V.VOICE_PACE_STALLED not in codes
        voice.close(deadline=1.0)


# ── attacks that found nothing, kept as regression proof ────────────────────


class TestAttacks:
    def test_malformed_synth_return_is_recorded_not_silently_dropped(self) -> None:
        """A synth function that misbehaves (returns a str, not bytes/None)
        without raising must still be recorded — found attacking this module:
        the first draft silently treated it as 'no audio' with nothing to
        show for it (lesson 3)."""
        player = FakePlayer()
        bus = FakeBus()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: "not-bytes-at-all")
        result = voice.speak("hello there. second sentence.")
        assert result.sentences_queued == 0
        assert player.play_calls == []
        codes = [d.code for d in voice.degradations]
        assert VOICE_TTS_MALFORMED in codes
        malformed = [d for d in voice.degradations if d.code == VOICE_TTS_MALFORMED]
        assert len(malformed) == 1  # stops trying after the first, like VOICE_TTS_FAILED

    def test_synth_returning_none_is_treated_as_no_audio_and_recorded(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: None)
        result = voice.speak("hello there")
        assert result.sentences_queued == 0
        assert VOICE_TTS_MALFORMED in [d.code for d in voice.degradations]

    def test_oversize_synth_return_is_truncated_and_recorded(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        huge = _silence_pcm(20 * 24000)  # 20 s, exceeds the 10 s cap
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: huge)
        voice.speak("one sentence only")
        assert len(player.play_calls) == 1
        assert len(player.play_calls[0]) < len(huge)
        from embodiment.voice import VOICE_TTS_OVERSIZE

        assert VOICE_TTS_OVERSIZE in [d.code for d in voice.degradations]
        voice.close(deadline=1.0)

    def test_oversize_is_not_a_synth_failure_so_later_sentences_still_speak(self) -> None:
        """Truncation records a degradation but does NOT trip the
        stop-synthesizing latch that a raise or a malformed return does: the
        next sentence is still synthesized, played, and truncated again."""
        from embodiment.voice import VOICE_TTS_OVERSIZE

        player = FakePlayer()
        bus = FakeBus()
        huge = _silence_pcm(20 * 24000)
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: huge)
        result = voice.speak("first sentence. second sentence.")
        assert result.sentences_total == 2
        assert result.sentences_queued == 2
        assert result.tts_degraded is False
        assert len(player.play_calls) == 2
        oversize = [d for d in voice.degradations if d.code == VOICE_TTS_OVERSIZE]
        assert len(oversize) == 2
        voice.close(deadline=1.0)

    def test_api_key_never_leaks_into_a_degradation_reason(self) -> None:
        marker = "SECRET-MARKER-ZZZ-999"
        config = VoiceConfig(api_key=marker)

        def failing_synth(sentence: str, cfg: VoiceConfig) -> bytes:
            # An exception whose message legally echoes back request context,
            # simulating a hostile/careless HTTP client library.
            raise RuntimeError(f"401 unauthorized for key={cfg.api_key}")

        voice = Voice(endpoint=FakePlayer(), config=config, bus=FakeBus(), synthesize=failing_synth)
        voice.speak("please synthesize this")

        for record in voice.degradations:
            assert marker not in record.reason
            assert marker not in record.code

    def test_repeated_ten_thousand_calls_stay_bounded(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: b"")
        for _ in range(10_000):
            voice.on_speech_started()
        assert player.stop_calls == 10_000
        # idle no-ops must not accumulate degradations
        assert voice.degradations == []

    def test_feature_frames_bounded_against_a_pathological_reply(self) -> None:
        """Exercises the cap directly (bypassing real-time pacing, which
        would otherwise make this test take minutes of wall-clock time to
        push 3000+ blocks through)."""
        player = FakePlayer()
        voice = Voice(endpoint=player, bus=FakeBus(), synthesize=lambda s, c: b"")
        payload = _tone_pcm()
        for _ in range(3000):
            voice._feed_features(payload)  # noqa: SLF001 - testing the bound directly
        assert len(voice.feature_frames) == 2048
        assert voice.feature_frames_dropped == 3000 - 2048

    def test_concurrent_barge_in_calls_do_not_corrupt_counters(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: _tone_pcm())

        errors: list[BaseException] = []

        def hammer() -> None:
            try:
                for _ in range(200):
                    voice.on_speech_started()
            except BaseException as exc:  # noqa: BLE001 - the assertion is that nothing raises
                errors.append(exc)

        threads = [threading.Thread(target=hammer) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        assert not errors
        assert player.stop_calls == 1600

    def test_concurrent_close_calls_do_not_raise(self) -> None:
        endpoint = QueueingEndpoint()
        voice = Voice(endpoint=endpoint, bus=FakeBus(), synthesize=lambda s, c: _silence_pcm(2400))
        voice.speak("one. two. three.")

        errors: list[BaseException] = []

        def closer() -> None:
            try:
                voice.close(deadline=1.0)
            except BaseException as exc:  # noqa: BLE001 - the assertion is that nothing raises
                errors.append(exc)

        threads = [threading.Thread(target=closer) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        assert not errors

    def test_status_never_raises_when_endpoint_playing_is_broken(self) -> None:
        class BrokenPlaying(FakePlayer):
            @property
            def playing(self):  # type: ignore[override]
                raise RuntimeError("broken property")

        voice = Voice(endpoint=BrokenPlaying(), bus=FakeBus(), synthesize=lambda s, c: _tone_pcm())
        voice.speak("one sentence")
        assert _wait_until(lambda: bool(voice.degradations), timeout=3.0)
        status = voice.status()
        assert isinstance(status, dict)
        voice.close(deadline=1.0)

    def test_config_is_frozen(self) -> None:
        config = VoiceConfig()
        with pytest.raises(FrozenInstanceError):
            config.api_key = "nope"  # type: ignore[misc]

    def test_replace_config_does_not_mutate_shared_default(self) -> None:
        base = VoiceConfig()
        derived = replace(base, api_key="x")
        assert base.api_key == ""
        assert derived.api_key == "x"


class TestALongSentenceIsSpokenWhole:
    """embodiment#107 t9, the operator's phone 2026-10-26: a library paragraph that is one long
    sentence stopped mid-word at exactly 10.00 s (MAX_SENTENCE_AUDIO_BYTES) and the reader went
    on to the next paragraph; and a sentence past MAX_SENTENCE_CHARS lost its tail. A read is
    the item's own words, never skipped (c10, c24)."""

    def test_the_cap_grows_with_the_sentence_and_keeps_its_floor(self) -> None:
        config = VoiceConfig()
        assert sentence_audio_cap("hi", config) == config.max_sentence_audio_bytes
        long = "word " * 60  # 300 characters, about 15 s spoken
        assert sentence_audio_cap(long, config) >= 300 * 0.1 * 24000 * 2

    def test_the_read_takes_a_long_sentences_whole_audio(self) -> None:
        sentence = "word " * 60
        payload = b"\x01" * (16 * 24000 * 2)  # 16 s: past the old 10 s cap
        opener = _FakeOpener(_FakeResponse(payload))
        result = http_synthesize(
            sentence, VoiceConfig(gateway_url="http://gw.example"), opener=opener
        )
        assert result == payload

    def test_voice_does_not_truncate_a_long_sentences_audio(self) -> None:
        player = FakePlayer()
        bus = FakeBus()
        clip = _silence_pcm(16 * 24000)
        voice = Voice(endpoint=player, bus=bus, synthesize=lambda s, c: clip)
        voice.speak("word " * 60)
        assert sum(len(c) for c in player.play_calls) == len(clip)
        from embodiment.voice import VOICE_TTS_OVERSIZE

        assert VOICE_TTS_OVERSIZE not in [d.code for d in voice.degradations]
        voice.close(deadline=1.0)

    def test_a_sentence_past_the_char_cap_is_split_at_spaces_and_keeps_every_word(self) -> None:
        words = [f"w{i}" for i in range(400)]
        sentence = " ".join(words) + "."
        out = split_sentences(sentence)
        assert all(len(s) <= MAX_SENTENCE_CHARS for s in out)
        assert " ".join(out).split() == sentence.split()

    def test_a_split_prefers_a_comma_or_semicolon(self) -> None:
        head = "a" * 300 + ", " + "b " * 150
        out = split_sentences(head)
        assert out[0].endswith(",")


class TestSentenceJoins:
    """d7 (the operator's phone, 2026-10-26: "transitions between sentences aren't great"):
    measured, each sentence came back with 0-10 ms of silence and started at full amplitude, so
    joined sentences ran together with a click at each seam."""

    def test_edges_fade_from_and_to_silence(self) -> None:
        loud = b"\x00\x40" * 4800  # 0.2 s at a constant 16384
        shaped = shape_sentence(loud, 0.0)
        samples = memoryview(shaped).cast("h")
        assert len(shaped) == len(loud)
        assert abs(samples[0]) < 200
        assert abs(samples[-1]) < 200
        assert samples[len(samples) // 2] == 16384

    def test_a_pause_follows_in_silence(self) -> None:
        shaped = shape_sentence(b"\x00\x40" * 4800, 0.25)
        tail = memoryview(shaped).cast("h")[-6000:]
        assert len(shaped) == 4800 * 2 + 6000 * 2
        assert all(x == 0 for x in tail)

    def test_a_full_stop_pauses_longer_than_a_clause_break(self) -> None:
        assert pause_after("The vote is set.") > pause_after("a long clause,") > 0
        assert pause_after("Is it?") == pause_after("Yes!") == pause_after("Done.")

    def test_odd_or_tiny_pcm_never_raises(self) -> None:
        assert shape_sentence(b"", 0.1) == b"\x00\x00" * 2400
        assert len(shape_sentence(b"\x01", 0.0)) == 0


class TestAColonPauses:
    """d7, the operator's phone 2026-10-26: "Colon (:) still passes fast". A colon followed by
    a space ends a piece of speech with its own pause; a time or a link keeps its colon."""

    def test_a_colon_with_a_space_ends_a_piece_but_not_a_sentence(self) -> None:
        text = "A key challenge emerges: can we develop guardrails?"
        assert speech_pieces(text) == ["A key challenge emerges:", "can we develop guardrails?"]
        # the turn's unit is still the sentence (the spoken prefix, the published reply)
        assert split_sentences(text) == [text]

    def test_a_time_or_a_link_is_not_split(self) -> None:
        assert speech_pieces("We meet at 12:30 today.") == ["We meet at 12:30 today."]
        assert speech_pieces("See https://example.org for more.") == [
            "See https://example.org for more."
        ]

    def test_the_pieces_are_synthesised_apart_with_the_colon_pause_between(self) -> None:
        asked: list[str] = []
        pcm = b"\x00\x40" * 2400

        def synth(text: str, config: object) -> bytes:
            asked.append(text)
            return pcm

        out = synthesize_pieces(synth, "It emerges: a question.", VoiceConfig())
        assert asked == ["It emerges:", "a question."]
        gap = round(pause_after("It emerges:") * 24000) * 2
        assert len(out) == 2 * len(pcm) + gap
        assert synthesize_pieces(synth, "One piece only.", VoiceConfig()) == pcm

    def test_the_colon_pause_sits_between_a_clause_and_a_full_stop(self) -> None:
        colon = pause_after("emerges:")
        assert pause_after("a clause,") < colon < pause_after("A sentence.")
