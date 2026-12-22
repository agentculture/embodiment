"""The voice's half of the spoken stream (``EMBODIMENT_SPOKEN_STREAM``): a short first piece,
and synthesis prepared ahead of speech. Off (never armed, nothing prepared), the voice sends
exactly the synthesis calls it sent before."""

from __future__ import annotations

import threading
from typing import Any

from embodiment.voice import (
    PAUSE_AFTER_SENTENCE_S,
    VOICE_TTS_FAILED,
    Prefetcher,
    Voice,
    VoiceConfig,
    head_split,
)
from embodiment.voice.prefetch import HEAD_MIN_CHARS, STREAM_BREATH_S, head_pause
from embodiment.voice.text import PAUSE_AFTER_COLON_S, SAMPLE_RATE_HZ
from tests._daemon_app_support_fakes import FakeEndpoint

LONG = "Today the harbour bridge is closed; the ferry runs every twenty minutes instead."
SECOND = "Take the early one."
PCM = b"\x10\x00" * 240  # 10 ms of a non-silent tone


def _voice(synth: Any) -> tuple[Voice, FakeEndpoint]:
    endpoint = FakeEndpoint()
    voice = Voice(
        endpoint=endpoint, config=VoiceConfig(gateway_url="http://g.invalid"), synthesize=synth
    )
    return voice, endpoint


def _recording() -> tuple[list[str], Any]:
    calls: list[str] = []

    def synth(text: str, config: Any) -> bytes:
        calls.append(text)
        return PCM

    return calls, synth


# ── where the first sentence is cut ──────────────────────────────────────────


def test_a_long_first_sentence_is_cut_at_its_first_semicolon() -> None:
    assert len(LONG) > HEAD_MIN_CHARS
    assert head_split(LONG) == (
        "Today the harbour bridge is closed;",
        "the ferry runs every twenty minutes instead.",
    )


def test_a_long_first_sentence_is_cut_at_its_first_colon() -> None:
    text = "Here is what changed on the harbour today: the ferry runs every twenty minutes."
    assert head_split(text) == (
        "Here is what changed on the harbour today:",
        "the ferry runs every twenty minutes.",
    )


def test_a_comma_is_never_a_boundary() -> None:
    # The owner, 2026-12-22: "let's make sure we don't split by a comma".
    text = "Today the harbour bridge is closed, and the ferry runs every twenty minutes instead."
    assert len(text) > HEAD_MIN_CHARS
    assert head_split(text) == (text, "")


def test_a_sentence_with_no_boundary_is_sent_whole() -> None:
    text = "The ferry runs every twenty minutes instead of the bridge today"
    assert head_split(text) == (text, "")


def test_a_short_sentence_is_never_cut() -> None:
    assert head_split("Yes, it is.") == ("Yes, it is.", "")


def test_a_number_a_time_and_a_hyphenated_word_are_never_split() -> None:
    text = "The well-known ferry carries 1,000 people at 12:30 every single day of the week"
    assert head_split(text) == (text, "")


def test_a_dash_is_never_a_boundary() -> None:
    for text in (
        "The bridge is closed- take the ferry that leaves at noon today",
        "The bridge is closed today - take the ferry that leaves at noon.",
    ):
        assert head_split(text) == (text, "")


def test_only_a_colon_keeps_a_pause_between_head_and_rest() -> None:
    assert head_pause("The bridge is closed;") == 0.0
    assert head_pause("Here is the plan:") == PAUSE_AFTER_COLON_S


# ── the head is synthesized and queued first, with no pause after it ─────────


def test_an_armed_voice_sends_the_short_head_first_and_plays_in_order() -> None:
    calls, synth = _recording()
    voice, endpoint = _voice(synth)
    voice.arm_head_cut()
    with voice.turn_speech():  # the turn's own calls (N3)
        result = voice.speak(LONG)
    head, rest = head_split(LONG)
    assert calls == [head, rest]
    assert len(endpoint.played) == 2
    assert len(endpoint.played[0]) == len(PCM)  # no pause inserted inside the sentence
    assert result.sentences_queued == 1  # one sentence, two pieces
    assert result.sentences_dropped == 0
    assert result.synth_pieces == 2
    assert result.first_piece_chars == len(head)
    assert result.first_synth_at is not None
    assert result.first_piece_synth_s is not None
    voice.close()


def test_the_cut_is_used_once_and_only_on_the_first_sentence() -> None:
    calls, synth = _recording()
    voice, endpoint = _voice(synth)
    voice.arm_head_cut()
    with voice.turn_speech():  # the turn's own calls (N3)
        voice.speak(f"{LONG} {LONG}")
        voice.speak(LONG)
    assert calls == [*head_split(LONG), LONG, LONG]
    pause = round(PAUSE_AFTER_SENTENCE_S * SAMPLE_RATE_HZ) * 2
    assert len(endpoint.played[1]) == len(PCM) + pause  # the rest keeps the sentence's pause
    voice.close()


def test_an_unarmed_voice_synthesizes_exactly_as_before() -> None:
    calls, synth = _recording()
    voice, endpoint = _voice(synth)
    voice.speak(LONG)
    assert calls == [LONG]
    assert len(endpoint.played) == 1
    assert voice.prefetch_status() is None
    voice.close()


def test_a_barge_in_before_the_rest_stops_it() -> None:
    holder: dict[str, Voice] = {}

    def synth(text: str, config: Any) -> bytes:
        if text.startswith("the ferry"):
            holder["v"].on_speech_started()
        return PCM

    voice, endpoint = _voice(synth)
    holder["v"] = voice
    voice.arm_head_cut()
    with voice.turn_speech():  # the turn's own calls (N3)
        result = voice.speak(LONG)
    assert result.interrupted
    assert len(endpoint.played) == 1  # the head only
    voice.close()


# ── prepared ahead ────────────────────────────────────────────────────────────


def test_a_prepared_sentence_is_synthesized_once_and_played_from_the_store() -> None:
    calls, synth = _recording()
    voice, endpoint = _voice(synth)
    voice.arm_head_cut()
    with voice.turn_speech():  # the turn's own calls (N3)
        assert voice.prepare(LONG, head=True) == 2
        assert voice.prepare(SECOND) == 1
        voice.speak(LONG)
        voice.speak(SECOND)
    assert calls == [*head_split(LONG), SECOND]  # in order, each once
    assert len(endpoint.played) == 3
    assert voice.prefetch_status()["hits"] == 3
    voice.close()


def test_a_piece_that_was_not_prepared_is_synthesized_when_spoken() -> None:
    calls, synth = _recording()
    voice, _ = _voice(synth)
    voice.prepare("Something else entirely.")
    voice.speak(SECOND)
    assert calls.count(SECOND) == 1
    assert voice.prefetch_clear() == 1
    voice.close()


def test_a_failed_prefetch_is_synthesized_again_and_recorded_as_before() -> None:
    attempts: list[str] = []

    def synth(text: str, config: Any) -> bytes:
        attempts.append(text)
        raise RuntimeError("tts down")

    voice, endpoint = _voice(synth)
    voice.prepare(SECOND)
    result = voice.speak(SECOND)
    assert attempts == [SECOND, SECOND]
    assert result.tts_degraded
    assert VOICE_TTS_FAILED in voice.degradation_counts
    assert endpoint.played == []
    voice.close()


def test_prepare_never_raises_on_odd_input() -> None:
    voice, _ = _voice(lambda text, config: PCM)
    assert voice.prepare(None) == 0  # type: ignore[arg-type]
    voice.close()


def test_the_store_is_bounded_and_cleared() -> None:
    started = threading.Event()
    release = threading.Event()

    def slow(text: str, config: Any) -> bytes:
        started.set()
        release.wait(5)
        return PCM

    store = Prefetcher(slow, VoiceConfig(), max_entries=2)
    assert store.offer("a.")
    assert store.offer("b.")
    assert not store.offer("c.")  # full
    assert not store.offer("a.")  # already held
    started.wait(5)
    assert store.clear() == 2
    release.set()
    assert store.take("a.") is None
    assert store.status()["misses"] == 1


# ── the breath between sentences, and whole groups (owner, 2026-12-21) ────────

SECOND_PCM = b"\x10\x00" * 24000  # one second: still queued when the next call plays


def test_an_armed_voice_breathes_between_sentences_not_inside_one() -> None:
    voice, endpoint = _voice(lambda text, config: SECOND_PCM)
    voice.arm_head_cut()
    with voice.turn_speech():  # the turn's own calls (N3)
        voice.speak(LONG)  # head and rest: no breath between them
        voice.speak(SECOND)
    breath = round(STREAM_BREATH_S * SAMPLE_RATE_HZ) * 2
    assert len(endpoint.played[0]) == len(SECOND_PCM)  # the head: nothing before it
    assert len(endpoint.played[1]) == len(SECOND_PCM)  # the rest: no breath inside the sentence
    assert len(endpoint.played[2]) == breath + len(SECOND_PCM)
    assert endpoint.played[2][:breath] == b"\x00" * breath
    assert 0.2 <= STREAM_BREATH_S <= 0.8  # a breath, not a stop
    voice.close()


def test_no_breath_after_a_gap_and_none_with_the_stream_off() -> None:
    voice, endpoint = _voice(lambda text, config: SECOND_PCM)
    voice.arm_head_cut()
    with voice.turn_speech():  # the turn's own calls (N3)
        voice.speak(SECOND)
        voice._drop_pace_buffer()  # nothing queued any more: the gap already happened
        voice.speak(SECOND)
    voice.arm_head_cut(False)
    voice.speak(SECOND)
    assert [len(p) for p in endpoint.played] == [len(SECOND_PCM)] * 3
    voice.close()


def test_speak_whole_sends_a_group_as_one_request_with_no_pause_inside() -> None:
    calls, synth = _recording()
    voice, endpoint = _voice(synth)
    group = "One more thing. Take the early one. It is faster."
    result = voice.speak_whole(group)
    assert calls == [group]
    assert len(endpoint.played) == 1
    assert len(endpoint.played[0]) == len(PCM)
    assert result.sentences_total == 1
    voice.close()


def test_queued_audio_is_read_from_the_pacing_buffer() -> None:
    voice, _ = _voice(lambda text, config: SECOND_PCM)
    assert voice.queued_audio_s() == 0.0
    voice.speak(SECOND)
    assert 0.0 < voice.queued_audio_s() <= 1.0
    voice.close()


def test_the_first_offered_piece_is_the_short_head_and_goes_out_at_once() -> None:
    order: list[str] = []
    voice, _ = _voice(lambda text, config: order.append(text) or PCM)
    started: list[Any] = []
    voice._prefetch = Prefetcher(
        lambda text, config: order.append(text) or PCM,
        VoiceConfig(),
        spawn=lambda job: started.append(job) or job(),
    )
    voice.prepare(LONG, head=True)
    assert order == list(head_split(LONG))  # the short head is the first request
    assert started  # synthesis starts on the offer itself: nothing waits before it
    voice.close()
