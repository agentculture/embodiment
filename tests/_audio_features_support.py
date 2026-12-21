"""Shared fakes, fixtures and helpers for the ``test_audio_features`` parts."""

from __future__ import annotations

import math
import random
import struct

from embodiment.audio.features import (
    BLOCK_SAMPLES,
    ENVELOPE_POINTS,
    SAMPLE_RATE_HZ,
    FeatureExtractor,
)

_INT16_MAX = 32767


_BUCKET_SAMPLES = BLOCK_SAMPLES // ENVELOPE_POINTS


_PAYLOAD_HARD_LIMIT = 8 * 1024


_PAYLOAD_BUDGET_CEILING = round(_PAYLOAD_HARD_LIMIT * 0.75)  # 6144 bytes


# Seeded once at module scope: deterministic, and importing `random` here
# (rather than inside a test function) keeps the import where every other
# import in this file lives.
_RNG = random.Random(1234)


def _tone_pcm(frequency_hz: float, duration_s: float, amplitude: float = 16000.0) -> bytes:
    """Real pcm16 mono little-endian bytes of a sine tone. No dithering."""
    n_samples = round(SAMPLE_RATE_HZ * duration_s)
    samples = [
        int(round(amplitude * math.sin(2.0 * math.pi * frequency_hz * i / SAMPLE_RATE_HZ)))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{len(samples)}h", *samples)


def _silence_pcm(duration_s: float) -> bytes:
    n_samples = round(SAMPLE_RATE_HZ * duration_s)
    return b"\x00\x00" * n_samples


def _quantize_step() -> float:
    """One quantization step in the published envelope range."""
    return 256.0  # matches features._QUANT_SCALE; see that module's docstring


def _feed_in_fixed_chunks(pcm: bytes, chunk_bytes: int) -> list[dict[str, object]]:
    extractor = FeatureExtractor()
    frames: list[dict[str, object]] = []
    for i in range(0, len(pcm), chunk_bytes):
        frames.extend(extractor.feed(pcm[i : i + chunk_bytes]))
    return frames
