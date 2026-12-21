"""Part of the ``test_audio_features`` suite: streaming.

Split from ``tests/test_audio_features.py``; helpers in ``tests/_audio_features_support.py``.
"""

from __future__ import annotations

import json
import random
import struct

import pytest

from embodiment.audio.features import (
    BLOCK_SAMPLES,
    ENVELOPE_POINTS,
    FLOOR_DB,
    SAMPLE_RATE_HZ,
    FeatureExtractor,
    decode_envelope,
    extract_features,
)
from tests._audio_features_support import (
    _PAYLOAD_BUDGET_CEILING,
    _PAYLOAD_HARD_LIMIT,
    _RNG,
    _feed_in_fixed_chunks,
    _silence_pcm,
    _tone_pcm,
)

# ---------------------------------------------------------------------------
# Streaming: FeatureExtractor buffers across chunked feed() calls
# ---------------------------------------------------------------------------


def test_streaming_yields_all_30_frames_regardless_of_chunk_size():
    """Pins the exact regression reported against a daemon-like feed: 1s of
    a 440 Hz tone fed in 20ms/30ms/50ms/100ms chunks used to yield 0, 0, 20
    and 30 of 30 frames respectively. It must now yield 30 of 30 in every
    case."""
    pcm = _tone_pcm(440.0, duration_s=1.0)
    for ms in (20, 30, 50, 100):
        chunk_bytes = SAMPLE_RATE_HZ * ms // 1000 * 2
        extractor = FeatureExtractor()
        total = sum(
            len(extractor.feed(pcm[i : i + chunk_bytes])) for i in range(0, len(pcm), chunk_bytes)
        )
        assert total == 30, f"{ms}ms chunks produced {total} of 30 frames"


@pytest.mark.parametrize("chunk_bytes", [1, 3, 960, 1440, 2400, 4800])
def test_chunked_feeding_matches_one_shot_for_fixed_chunk_sizes(chunk_bytes):
    """960/1440/2400/4800 bytes are exactly 20ms/30ms/50ms/100ms of pcm16 at
    24kHz. The concatenated frames from chunked feeding must be identical to
    the one-shot result on the same buffer."""
    pcm = _tone_pcm(440.0, duration_s=1.0)
    expected = extract_features(pcm)

    got = _feed_in_fixed_chunks(pcm, chunk_bytes)
    assert got == expected


def test_chunked_feeding_matches_one_shot_for_random_sized_chunks():
    pcm = _tone_pcm(440.0, duration_s=1.0)
    expected = extract_features(pcm)

    rng = random.Random(99)
    extractor = FeatureExtractor()
    got: list[dict[str, object]] = []
    i = 0
    while i < len(pcm):
        size = rng.randint(1, 4000)
        got.extend(extractor.feed(pcm[i : i + size]))
        i += size

    assert got == expected


def test_odd_trailing_byte_is_reassembled_not_dropped():
    """A sample split across two feed() calls must be reassembled: feeding
    one byte at a time must reach the same frame count as feeding the whole
    buffer at once."""
    pcm = _tone_pcm(440.0, duration_s=1.0)
    expected = extract_features(pcm)

    got = _feed_in_fixed_chunks(pcm, 1)
    assert got == expected


def test_flush_discards_incomplete_tail_without_emitting():
    extractor = FeatureExtractor()
    partial = _tone_pcm(440.0, duration_s=0.01)  # well under one block
    frames = extractor.feed(partial)
    assert frames == []

    extractor.flush()
    assert extractor.feed(b"") == []

    # The flushed tail is gone: feeding a full block afterwards must not
    # somehow combine with what was flushed.
    one_block = _tone_pcm(440.0, duration_s=BLOCK_SAMPLES / SAMPLE_RATE_HZ)
    frames = extractor.feed(one_block)
    assert len(frames) == 1


def test_reset_clears_buffer_and_floor():
    extractor = FeatureExtractor()
    extractor.feed(_tone_pcm(440.0, duration_s=1.0))
    extractor.reset()

    silence = _silence_pcm(duration_s=1.0)
    frames = extractor.feed(silence)
    assert frames
    # After reset, the floor starts fresh rather than remembering the prior
    # loud level — the very first block's floor is its own level (FLOOR_DB
    # for silence), not something inherited from before the reset.
    assert frames[0]["noise_floor_db"] == FLOOR_DB


def test_extract_features_is_one_code_path_via_feature_extractor():
    """extract_features must not duplicate FeatureExtractor's block logic —
    it is defined in terms of it, so the two paths cannot silently drift."""
    pcm = _tone_pcm(440.0, duration_s=1.0)
    assert extract_features(pcm) == FeatureExtractor().feed(pcm)


# ---------------------------------------------------------------------------
# Criterion 3 — payload size budget
# ---------------------------------------------------------------------------


def test_one_second_of_audio_payload_under_8kb():
    pcm = _tone_pcm(440.0, duration_s=1.0)
    frames = extract_features(pcm)

    payload = json.dumps(frames)
    assert len(payload) < _PAYLOAD_HARD_LIMIT, f"payload is {len(payload)} bytes"


def test_one_second_of_silence_payload_under_8kb():
    pcm = _silence_pcm(duration_s=1.0)
    frames = extract_features(pcm)

    payload = json.dumps(frames)
    assert len(payload) < _PAYLOAD_HARD_LIMIT


def test_one_second_of_noise_payload_under_8kb():
    """White-noise-like content is the worst case for the envelope — every
    bucket's min/max can differ from its neighbours."""
    n_samples = SAMPLE_RATE_HZ
    samples = [_RNG.randint(-32768, 32767) for _ in range(n_samples)]
    pcm = struct.pack(f"<{n_samples}h", *samples)

    payload = json.dumps(extract_features(pcm))
    assert len(payload) < _PAYLOAD_HARD_LIMIT, f"payload is {len(payload)} bytes"


def test_worst_case_payload_stays_under_75_percent_of_budget():
    """A canary well ahead of the hard 8 kB criterion: the next field added
    to a frame should fail THIS test before it breaks criterion 3 outright."""
    tone_pcm = _tone_pcm(440.0, duration_s=1.0)

    rng = random.Random(4321)
    noise_samples = [rng.randint(-32768, 32767) for _ in range(SAMPLE_RATE_HZ)]
    noise_pcm = struct.pack(f"<{SAMPLE_RATE_HZ}h", *noise_samples)

    silence_pcm = _silence_pcm(duration_s=1.0)

    for label, pcm in (("tone", tone_pcm), ("silence", silence_pcm), ("noise", noise_pcm)):
        payload_len = len(json.dumps(extract_features(pcm)))
        assert payload_len < _PAYLOAD_BUDGET_CEILING, (
            f"{label} payload is {payload_len} bytes, at or above 75% of the "
            f"{_PAYLOAD_HARD_LIMIT}-byte budget ({_PAYLOAD_BUDGET_CEILING} bytes)"
        )


# ---------------------------------------------------------------------------
# Never raises on malformed input
# ---------------------------------------------------------------------------


def test_empty_buffer_returns_empty_list():
    assert extract_features(b"") == []


def test_odd_byte_length_does_not_raise():
    frames = extract_features(b"\x01\x02\x03")
    assert frames == []


def test_buffer_shorter_than_one_block_does_not_raise():
    frames = extract_features(b"\x00\x01" * 10)
    assert frames == []


def test_garbage_bytes_do_not_raise():
    """Arbitrary bytes are still valid PCM: 2560 bytes is one full block and a tail."""
    frames = extract_features(bytes(range(256)) * 10)
    assert len(frames) == 1
    mins, maxes = decode_envelope(frames[0])
    assert len(mins) == len(maxes) == 16
    assert all(lo <= hi for lo, hi in zip(mins, maxes))


@pytest.mark.parametrize("bad", [None, 12345, "not bytes", [1, 2, 3]])
def test_non_bytes_input_does_not_raise(bad):
    frames = extract_features(bad)
    assert frames == []


@pytest.mark.parametrize("bad", [None, 12345, "not bytes", [1, 2, 3]])
def test_feature_extractor_feed_non_bytes_input_does_not_raise_or_corrupt_state(bad):
    partial = _tone_pcm(440.0, duration_s=0.01)  # well under one block
    extractor = FeatureExtractor()
    extractor.feed(partial)
    assert extractor.feed(bad) == []

    # State is untouched: the buffered partial block still completes normally.
    remaining_bytes = BLOCK_SAMPLES * 2 - len(partial)
    rest = _tone_pcm(440.0, duration_s=1.0)[len(partial) : len(partial) + remaining_bytes]
    frames = extractor.feed(rest)
    assert frames  # the buffered partial block eventually completed


# ---------------------------------------------------------------------------
# Shape / contract
# ---------------------------------------------------------------------------


def test_frames_are_json_serialisable_plain_data():
    pcm = _tone_pcm(440.0, duration_s=0.5)
    frames = extract_features(pcm)

    # Round-trips cleanly and produces the same plain structures back.
    round_tripped = json.loads(json.dumps(frames))
    assert round_tripped == frames


def test_block_size_matches_roughly_33ms():
    block_ms = 1000.0 * BLOCK_SAMPLES / SAMPLE_RATE_HZ
    assert 30.0 <= block_ms <= 40.0


def test_envelope_lengths_are_stable_and_bucketed():
    pcm = _tone_pcm(440.0, duration_s=1.0)
    frames = extract_features(pcm)

    for frame in frames:
        env_min, env_max = decode_envelope(frame)
        assert len(env_min) == ENVELOPE_POINTS
        assert len(env_max) == ENVELOPE_POINTS
        assert ENVELOPE_POINTS < BLOCK_SAMPLES


def test_one_second_tone_yields_expected_block_count():
    pcm = _tone_pcm(440.0, duration_s=1.0)
    frames = extract_features(pcm)
    expected_blocks = SAMPLE_RATE_HZ // BLOCK_SAMPLES
    assert len(frames) == expected_blocks


def test_waveform_and_env_min_max_fields_are_gone():
    """The superseded fields must not linger alongside ``env`` — nothing
    consumes them, and keeping them would inflate the payload for no
    reason."""
    pcm = _tone_pcm(440.0, duration_s=1.0)
    frames = extract_features(pcm)
    for frame in frames:
        assert "waveform" not in frame
        assert "env_min" not in frame
        assert "env_max" not in frame
        assert "env" in frame
