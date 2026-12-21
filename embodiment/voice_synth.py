"""embodiment.voice_synth — the default HTTP synthesizer and its bounded read.

Moved out of :mod:`embodiment.voice` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

The request body (round 2, defect 2)
---------------------------------------
:func:`http_synthesize` used to send ``"voice": "default"`` whenever
``config.voice`` was empty. Reading lobes' own
``lobes/realtime/audio_facade.py::parse_speech_request`` (not a live call —
this module still has no live gateway in its own tests) shows that a PRESENT
``voice`` value is read as a voice NAME or a ``.wav`` path for cloning, and
``settings.default_voice`` is only used when the key is absent or ``None`` —
so the literal string ``"default"`` used to reach the synthesizer (Chatterbox)
as a voice it does not have, rather than as "use your own default". Fixed:
the ``"voice"`` key is now omitted entirely from the request body when
``config.voice`` is empty. ``"response_format": "pcm"`` is unchanged — lobes'
``SUPPORTED_FORMATS`` is ``("wav", "pcm")``.

Round 4 — a rebased-tree review found two more defects and one live symptom
------------------------------------------------------------------------------
1. **A dribbling gateway could block ``speak()`` unboundedly.**
   ``urlopen(..., timeout=speech_deadline)`` bounds each individual socket
   operation, not the whole response body — a server sending one byte every
   ``speech_deadline - epsilon`` seconds never trips the socket timeout and
   never stops. :func:`http_synthesize` now reads the body in bounded chunks
   under a SEPARATE total deadline (:func:`_read_deadline`), derived from
   what it bounds: the worst case is reading
   :data:`MAX_SENTENCE_AUDIO_BYTES` at a conservative floor rate
   (:data:`MIN_TTS_STREAM_BYTES_PER_S`), plus one ``speech_deadline`` (the
   one in-flight ``read()`` call that cannot be pre-empted once started).
   Reading also now stops the instant it would exceed
   ``max_sentence_audio_bytes + 1`` — one byte past the cap is enough to
   detect oversize, which the existing truncate-and-record path already
   handles, so this never reads further than it has to. Expiry raises
   :class:`VoiceReadTimeoutError`, recorded as
   :data:`VOICE_TTS_READ_TIMEOUT` — distinct from the generic
   :data:`VOICE_TTS_FAILED`, so a host can tell "the gateway is dribbling"
   from "the call failed outright". Test: a fake response whose ``read(n)``
   sleeps.
2. **The bearer key could follow a redirect to another host.** stdlib
   ``urlopen`` (unlike a browser) resends ``Authorization`` across a 3xx to a
   different origin. :func:`http_synthesize` now goes through
   :data:`_REDIRECT_REFUSING_OPENER`, whose :class:`_NoRedirectHandler`
   refuses every redirect outright (raises
   :class:`VoiceRedirectRefusedError`, recorded as
   :data:`VOICE_TTS_REDIRECT_REFUSED`) rather than following any of them —
   the key never leaves the one origin ``config.gateway_url`` names. Test: a
   302 to another host yields the degradation and the fake handler is
   called exactly once (no second request follows the ``Location`` header).

"""

from __future__ import annotations

import json
import time
import urllib.request
from typing import Any, Optional

from embodiment.audio.features import SAMPLE_RATE_HZ
from embodiment.voice_text import mark_language
from embodiment.voice_vocab import (
    BYTES_PER_SAMPLE,
    MIN_TTS_STREAM_BYTES_PER_S,
    READ_CHUNK_BYTES,
    SPEECH_ROUTE,
    VoiceConfig,
)


class VoiceSynthesizeError(Exception):
    """Base for :func:`http_synthesize`'s own recognized failure modes
    (round 4) — distinct from a generic network/HTTP exception so
    :class:`Voice` can record a fault-specific degradation code instead of
    the generic :data:`VOICE_TTS_FAILED` (CLAUDE.md lesson 4: name the fault
    the host would look for)."""


class VoiceReadTimeoutError(VoiceSynthesizeError):
    """The response body was not fully read within its total deadline —
    see :func:`_read_deadline`. Recorded as :data:`VOICE_TTS_READ_TIMEOUT`."""


class VoiceRedirectRefusedError(VoiceSynthesizeError):
    """The gateway answered with a redirect and :class:`_NoRedirectHandler`
    refused to follow it. Recorded as :data:`VOICE_TTS_REDIRECT_REFUSED`."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses EVERY redirect outright (round 4, defect 2).

    stdlib ``urlopen``'s default redirect handling resends every request
    header — including ``Authorization`` — to whatever host the ``Location``
    header names; a browser strips it, but this module is not a browser.
    Overriding :meth:`redirect_request` (the ONE method every
    ``HTTPRedirectHandler.http_error_30x`` alias calls internally) to raise
    is the seam that stops that: raising here propagates straight out of
    ``opener.open()``, so no second request is ever issued and the key never
    reaches a second origin, same-host or not.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise VoiceRedirectRefusedError(f"refused redirect: status={code}")


#: Built once, module-level, and reused by every :func:`http_synthesize`
#: call that does not inject its own ``opener`` (the test seam). Stateless
#: and safe to share: an ``OpenerDirector`` holds no per-request state.
_REDIRECT_REFUSING_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def sentence_audio_cap(sentence: str, config: VoiceConfig) -> int:
    """The most audio bytes one sentence may synthesise to: the configured floor, or the
    sentence's length at :data:`MAX_AUDIO_S_PER_CHAR`, whichever is larger (whole samples)."""
    per_char = max(0.0, float(config.max_audio_s_per_char)) * SAMPLE_RATE_HZ * BYTES_PER_SAMPLE
    derived = int(len(sentence) * per_char)
    cap = max(int(config.max_sentence_audio_bytes), derived)
    return cap - cap % BYTES_PER_SAMPLE


def _read_deadline(config: VoiceConfig, max_bytes: Optional[int] = None) -> float:
    """Total wall-clock budget for reading one sentence's whole response body.

    Derived from what it bounds (lesson 1), not chosen freely: the worst
    case a HEALTHY-but-slow gateway can legitimately take is reading
    ``max_sentence_audio_bytes`` at the conservative floor rate
    :data:`MIN_TTS_STREAM_BYTES_PER_S`, plus one ``speech_deadline`` — the
    one ``read()`` call already in flight when this deadline is checked
    cannot be pre-empted mid-call (it is itself bounded by the socket
    timeout ``urlopen`` was given), so the total wall-clock overshoot this
    function can incur beyond its own deadline is bounded by one more
    ``speech_deadline``, never unbounded.
    """
    cap = config.max_sentence_audio_bytes if max_bytes is None else max_bytes
    return config.speech_deadline + (cap / MIN_TTS_STREAM_BYTES_PER_S)


def _read_bounded(response: Any, *, max_bytes: int, deadline_s: float) -> bytes:
    """Read *response* in bounded chunks, never past ``max_bytes + 1`` bytes
    and never past *deadline_s* seconds total. Round 4, defect 1.

    Stopping at ``max_bytes + 1`` is enough for :meth:`Voice._speak`'s
    existing oversize path (:data:`VOICE_TTS_OVERSIZE`) to detect and
    truncate — this function does not need to know the cap's own meaning,
    only to stop reading once it is unambiguously exceeded, so a hostile or
    misbehaving gateway cannot make this read arbitrarily much into memory
    either.
    """
    start = time.monotonic()
    limit = max_bytes + 1
    chunks: list[bytes] = []
    total = 0
    while total < limit:
        remaining = deadline_s - (time.monotonic() - start)
        if remaining <= 0:
            raise VoiceReadTimeoutError(f"exceeded {deadline_s:.1f}s reading response body")
        to_read = min(READ_CHUNK_BYTES, limit - total)
        chunk = response.read(to_read)
        if not chunk:
            break  # EOF
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def http_synthesize(sentence: str, config: VoiceConfig, *, opener: Optional[Any] = None) -> bytes:
    """The default :data:`SynthesizeFn`: ``POST /v1/audio/speech`` on the lobes gateway.

    Raises on any failure — network, non-2xx, redirect, a stalled body, or a
    malformed origin — so :class:`Voice` can fold every failure through
    :func:`~embodiment.safe_reason.describe_exception`, with
    :class:`VoiceReadTimeoutError`/:class:`VoiceRedirectRefusedError` caught
    ahead of the generic case for their own fault-specific codes (round 4).
    The api key goes ONLY into the ``Authorization`` header, never the URL,
    and never follows a redirect to any other origin — see
    :class:`_NoRedirectHandler`. The ``voice`` field is omitted entirely when
    ``config.voice`` is empty — see the module docstring's "The request
    body" section for why sending the literal string ``"default"`` is wrong.

    *opener* is an injectable seam (defaults to the module's own
    :data:`_REDIRECT_REFUSING_OPENER`) — tests supply a fake one rather than
    reaching into ``urllib`` internals.

    Not exercised against a live gateway by this task's own tests — every
    test here injects a fake :data:`SynthesizeFn` or a fake *opener* — so
    this function's actual wire shape is this module's own best reading of
    "POST /v1/audio/speech ... pcm16 @ 24 kHz mono" plus a reading of lobes'
    own ``parse_speech_request``, unverified against a running lobes
    instance.
    """
    origin = config.gateway_url.rstrip("/")
    url = f"{origin}{SPEECH_ROUTE}"
    if not url.startswith(("http://", "https://")):
        raise ValueError("gateway_url must be http(s)")
    payload: dict[str, str] = {"input": mark_language(sentence), "response_format": "pcm"}
    if config.voice:
        payload["voice"] = config.voice
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    request = urllib.request.Request(  # nosec B310 - scheme checked above
        url, data=body, headers=headers, method="POST"
    )
    active_opener = opener if opener is not None else _REDIRECT_REFUSING_OPENER
    with active_opener.open(  # nosec B310 - scheme checked above, redirects refused
        request, timeout=config.speech_deadline
    ) as response:
        cap = sentence_audio_cap(sentence, config)
        return _read_bounded(response, max_bytes=cap, deadline_s=_read_deadline(config, cap))
