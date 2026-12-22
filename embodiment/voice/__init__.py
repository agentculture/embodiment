"""embodiment.voice — sentence-split synthesis, playback, and barge-in (plan task ``t12``).

What this module does
----------------------
Turns a reply string into spoken audio: split the text into sentences, ask the
lobes gateway (``POST /v1/audio/speech``) to synthesize each one to pcm16 mono
24 kHz bytes, and hand each chunk to an :class:`~embodiment.audio.endpoint.AudioEndpoint`'s
:meth:`~embodiment.audio.endpoint.AudioEndpoint.play`. On a barge-in signal
(the daemon's own reading of a ``speech_started`` event off the ears socket —
see :mod:`embodiment.realtime.wire`) arriving mid-utterance, output stops and
whatever text was never spoken is dropped and recorded, never guessed at or
silently continued.

The seams this module depends on, and does NOT own
----------------------------------------------------
- **The endpoint.** :class:`~embodiment.audio.endpoint.AudioEndpoint` (task
  ``t7``) as it stands on ``realtime/phase-b`` today. This module calls
  ``play``/``stop_playback``/``playing`` only — it never attaches, detaches,
  mutes or closes the endpoint, because those are the daemon's lifecycle
  calls, not a single utterance's.
- **The speech-onset signal.** This module has no socket and no event loop.
  :meth:`Voice.on_speech_started` is a plain method a caller invokes — fed by
  whatever reads :class:`embodiment.realtime.wire.SpeechStarted` off
  :class:`embodiment.realtime.client.RealtimeEars.events` (task ``t15`` wires
  that). Passing the event object itself is optional and unused beyond
  presence — the method takes a barge-in as a fact, not a payload to inspect.
- **The bus.** ``bus`` is any object with a ``publish(kind, data)`` method
  shaped like :class:`embodiment.bus.Bus` — injected, never imported, so this
  module adds no dependency on ``events_cli``/``paho-mqtt`` and a test can pass
  a bare double. ``bus=None`` is a supported, degrading configuration (C3): no
  bus configured records :data:`VOICE_NO_BUS` and moves on, never raises.
- **The feature extractor.** :class:`embodiment.audio.features.FeatureExtractor`
  (task ``t8``). Fed the EXACT bytes handed to ``play`` — never the bytes TTS
  returned before a failed or dropped play — so the oscilloscope trace a
  dashboard draws reflects what was actually spoken, not what was merely
  synthesized. See "Feeding is paced in real time" below — this is what round
  2 of this task fixed.

The barge-in bound is a clock, not a hope
------------------------------------------
Acceptance criterion 1 sets the bound at 200 ms — this module does not invent
a tighter one, it makes the 200 ms REAL: :meth:`Voice.on_speech_started` does a
small, fixed amount of work before returning — set an in-process flag, drop
the (in-memory, not-yet-paced) pacing buffer under its own lock, and call
``endpoint.stop_playback()`` — with no lock shared with the synthesis loop, no
I/O, and no wait for the in-flight sentence loop or the pacing thread to
notice anything. Both the sentence loop (:meth:`Voice.speak`) and the pacing
thread poll the SAME flag and stop on their own schedule; :meth:`on_speech_started`
never waits for either of them, because the audio was already cut by the
direct call. What ``stop_playback`` itself costs is the endpoint's contract to
honour (:mod:`embodiment.audio.endpoint`'s docstring), not this module's —
this module's own contribution to the 200 ms budget is, and must stay,
effectively zero.

Where the rest of the design record lives
-----------------------------------------
The constants, the degradation vocabulary and the value types are in
:mod:`embodiment.voice.vocab` (with "queued, not delivered", the vocabulary and
"no speech in a record"), sentence splitting in :mod:`embodiment.voice.text`,
the HTTP synthesizer (the request body and the bounded read) in
:mod:`embodiment.voice.synth`, the endpoint swap and the trace drain in
:mod:`embodiment.voice.endpoint`, the real-time pacing in
:mod:`embodiment.voice.pace` and the sentence loop in
:mod:`embodiment.voice.speak`. This module is the facade: it re-exports every
name that used to live here and assembles :class:`Voice` from those mixins.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

from embodiment import safe_reason
from embodiment.audio.features import FeatureExtractor

__all__ = [
    "SPEECH_ROUTE",
    "DEFAULT_GATEWAY_URL",
    "MAX_REPLY_CHARS",
    "MAX_SENTENCE_CHARS",
    "MAX_SENTENCES",
    "MAX_SENTENCE_AUDIO_BYTES",
    "MAX_AUDIO_S_PER_CHAR",
    "sentence_audio_cap",
    "shape_sentence",
    "pause_after",
    "speech_pieces",
    "synthesize_pieces",
    "BARGE_IN_BOUND_S",
    "MAX_FEATURE_FRAMES",
    "PACE_SLICE_S",
    "PACE_SLICE_BYTES",
    "PACE_STALL_TICKS",
    "BYTES_PER_SAMPLE",
    "VOICE_TTS_FAILED",
    "VOICE_TTS_MALFORMED",
    "VOICE_TTS_OVERSIZE",
    "VOICE_TTS_READ_TIMEOUT",
    "VOICE_TTS_REDIRECT_REFUSED",
    "VOICE_ENDPOINT_FAILED",
    "VOICE_PREFETCH_FAILED",
    "Prefetcher",
    "head_split",
    "VOICE_BARGE_IN",
    "VOICE_PACE_STALLED",
    "VOICE_NO_BUS",
    "VOICE_PUBLISH_FAILED",
    "MIN_TTS_STREAM_BYTES_PER_S",
    "READ_CHUNK_BYTES",
    "VoiceDegradation",
    "VoiceConfig",
    "SpeakResult",
    "VoiceCloseReport",
    "SynthesizeFn",
    "VoiceSynthesizeError",
    "VoiceReadTimeoutError",
    "VoiceRedirectRefusedError",
    "split_sentences",
    "http_synthesize",
    "Voice",
]

from embodiment.voice.endpoint import (  # noqa: F401
    _VoiceEndpoint,
)
from embodiment.voice.pace import (  # noqa: F401
    _VoicePace,
)
from embodiment.voice.prefetch import (  # noqa: F401
    Prefetcher,
    _VoicePrefetch,
    head_split,
)
from embodiment.voice.speak import (  # noqa: F401
    _VoiceSpeak,
)
from embodiment.voice.synth import (  # noqa: F401
    _REDIRECT_REFUSING_OPENER,
    VoiceReadTimeoutError,
    VoiceRedirectRefusedError,
    VoiceSynthesizeError,
    _NoRedirectHandler,
    _read_bounded,
    _read_deadline,
    http_synthesize,
    sentence_audio_cap,
)
from embodiment.voice.text import (  # noqa: F401
    _CLAUSE_BREAK,
    _COLON_END,
    _HEBREW_LETTER,
    _LANG_TAG,
    _LATIN_LETTER,
    _LATIN_RUN,
    _SENTENCE_END,
    _SENTENCE_STOP,
    FADE_S,
    PAUSE_AFTER_CLAUSE_S,
    PAUSE_AFTER_COLON_S,
    PAUSE_AFTER_SENTENCE_S,
    _split_long,
    mark_language,
    pause_after,
    shape_sentence,
    speech_pieces,
    split_sentences,
    synthesize_pieces,
)
from embodiment.voice.vocab import (  # noqa: F401
    BARGE_IN_BOUND_S,
    BYTES_PER_SAMPLE,
    DEFAULT_GATEWAY_URL,
    MAX_AUDIO_S_PER_CHAR,
    MAX_FEATURE_FRAMES,
    MAX_REPLY_CHARS,
    MAX_SENTENCE_AUDIO_BYTES,
    MAX_SENTENCE_CHARS,
    MAX_SENTENCES,
    MIN_TTS_STREAM_BYTES_PER_S,
    PACE_SLICE_BYTES,
    PACE_SLICE_S,
    PACE_SLICE_SAMPLES,
    PACE_STALL_TICKS,
    READ_CHUNK_BYTES,
    SPEECH_ROUTE,
    VOICE_BARGE_IN,
    VOICE_ENDPOINT_FAILED,
    VOICE_NO_BUS,
    VOICE_PACE_STALLED,
    VOICE_PREFETCH_FAILED,
    VOICE_PUBLISH_FAILED,
    VOICE_TTS_FAILED,
    VOICE_TTS_MALFORMED,
    VOICE_TTS_OVERSIZE,
    VOICE_TTS_READ_TIMEOUT,
    VOICE_TTS_REDIRECT_REFUSED,
    SpeakResult,
    SynthesizeFn,
    VoiceCloseReport,
    VoiceConfig,
    VoiceDegradation,
    _SpeakProgress,
)


class Voice(_VoiceEndpoint, _VoicePace, _VoiceSpeak, _VoicePrefetch):
    """Sentence-split synthesis, playback, and barge-in for one reply at a time.

    Args:
        endpoint: an :class:`~embodiment.audio.endpoint.AudioEndpoint` (or a
            structurally-compatible double). Only ``play``/``stop_playback``/
            ``playing`` are called — see the module docstring.
        config: a :class:`VoiceConfig`. Defaults to one with an unreachable
            placeholder gateway; a real host supplies its own.
        bus: anything with a ``publish(kind, data)`` method, or ``None``. See
            the module docstring's bus section.
        features: a :class:`~embodiment.audio.features.FeatureExtractor`. A
            fresh one is created when omitted.
        synthesize: the :data:`SynthesizeFn` to call. Defaults to
            :func:`http_synthesize`; tests inject a fake.
    """

    def __init__(
        self,
        *,
        endpoint: Any,
        config: Optional[VoiceConfig] = None,
        bus: Optional[Any] = None,
        features: Optional[FeatureExtractor] = None,
        synthesize: Optional[SynthesizeFn] = None,
    ) -> None:
        self._endpoint = endpoint
        #: Guards reads/writes of :attr:`_endpoint` itself (round 3) — see
        #: :meth:`set_endpoint`. Deliberately separate from ``_state_lock``:
        #: this lock is held only for the instant it takes to read or swap a
        #: reference, never across a call into the endpoint itself.
        self._endpoint_lock = threading.Lock()
        self._config = config or VoiceConfig()
        self._bus = bus
        self._features = features if features is not None else FeatureExtractor()
        self._synthesize = synthesize or http_synthesize
        self._prefetch: Optional[Prefetcher] = None  # EMBODIMENT_SPOKEN_STREAM only
        self._phrases: dict[str, bytes] = {}  # EMBODIMENT_SPOKEN_FILLERS only
        self._head_cut = False
        self._call_scope = threading.local()  # speak_whole / turn_speech, per call (N3)
        self._breath_s = 0.0
        self._breath_due = False

        self._interrupted = threading.Event()
        self._speaking = threading.Event()
        self._state_lock = threading.Lock()
        self._last_discarded_samples = 0

        #: Bounded (lesson: nothing here grows without limit). Each entry is a
        #: recorded, host-visible transition (C3).
        self.degradations: list[VoiceDegradation] = []
        self.degradation_counts: dict[str, int] = {}
        #: The :class:`~embodiment.audio.features.FeatureExtractor` frames for
        #: bytes this module has, so far, PACED into the extractor at real
        #: time — see criterion 3 and the module docstring's pacing section.
        #: Bounded by :data:`MAX_FEATURE_FRAMES`.
        self.feature_frames: list[dict[str, object]] = []
        self.feature_frames_dropped = 0
        #: Samples that were queued to ``play()`` but never made it into the
        #: paced trace (a barge-in, a close, or a stalled endpoint cut them
        #: off first). Live — grows even after a ``speak()`` call has
        #: returned. See :class:`SpeakResult` for a point-in-time snapshot.
        self.queued_not_traced = 0

        # ── the real-time pacing thread (round 2) ───────────────────────
        self._pace_buffer = bytearray()
        self._pace_cv = threading.Condition()
        self._pace_thread: Optional[threading.Thread] = None
        self._pace_stop = threading.Event()
        self._pace_stall_ticks = 0

    # ── barge-in ─────────────────────────────────────────────────────────

    def on_speech_started(self, event: object = None) -> int:
        """A speech-onset signal arrived (barge-in). Stop output NOW.

        Safe to call from any thread, at any time, including when nothing is
        speaking (then it is a harmless no-op that still returns 0 — the same
        idempotence :meth:`~embodiment.audio.endpoint.AudioEndpoint.stop_playback`
        itself promises). *event* is accepted and ignored beyond presence —
        see the module docstring. Never raises (C3): an endpoint whose
        ``stop_playback`` itself raises is recorded as
        :data:`VOICE_ENDPOINT_FAILED` and this still returns 0.

        Also drops whatever is still sitting in the real-time pacing buffer,
        immediately, under its own lock — a fast, in-memory operation, so it
        costs nothing measurable against the 200 ms bound — and counts it on
        :attr:`queued_not_traced`, so criterion 3's trace is corrected the
        instant a barge-in is reported rather than whenever the pacing thread
        next happens to notice.

        Returns the number of 24 kHz samples the endpoint discarded.
        """
        self._interrupted.set()
        discarded = self._stop_endpoint(self._current_endpoint())
        with self._state_lock:
            self._last_discarded_samples = discarded
        self._drop_pace_buffer()
        return discarded

    # ── speaking ─────────────────────────────────────────────────────────

    def speak(self, text: object) -> SpeakResult:
        """Speak one reply. Never raises (C3, verbatim per the instruction).

        Publishes the reply text as an event FIRST — before any synthesis or
        playback is attempted — so criterion 2 ("a TTS failure yields one
        degradation record and the reply text is still published as an
        event") holds even for a reply that fails on its very first sentence,
        and so a crash mid-playback still leaves the transcript-facing record
        behind it.

        Returns as soon as every sentence has been synthesized and QUEUED to
        the endpoint (or dropped/failed) — it does NOT wait for real-time
        playback or pacing to finish; see :attr:`SpeakResult.sentences_queued`
        and the module docstring's "Naming" section.
        """
        self._interrupted.clear()
        with self._state_lock:
            self._last_discarded_samples = 0
        self._speaking.set()
        try:
            reply_text = text if isinstance(text, str) else ""
            published = self._publish_reply(reply_text)
            return self._speak(reply_text, published=published)
        finally:
            self._speaking.clear()

    # ── shutdown (lesson 6) ─────────────────────────────────────────────

    def close(self, deadline: float = 2.0) -> VoiceCloseReport:
        """Idempotent, never raises, returns within *deadline* seconds.

        Stops the pacing thread with a bounded join and drops (counting)
        whatever was left in the pacing buffer, so a host that shuts down
        mid-utterance still gets an honest, final accounting rather than a
        thread left silently running past its owner's lifetime.
        """
        start = time.monotonic()
        try:
            self._pace_stop.set()
            self._drop_pace_buffer()
            with self._pace_cv:
                self._pace_cv.notify_all()
            thread = self._pace_thread
            stopped = True
            if thread is not None:
                remaining = max(0.0, deadline - (time.monotonic() - start))
                thread.join(timeout=remaining)
                stopped = not thread.is_alive()
            elapsed = time.monotonic() - start
            with self._state_lock:
                queued_not_traced = self.queued_not_traced
            return VoiceCloseReport(
                pace_thread_stopped=stopped,
                elapsed_s=elapsed,
                queued_not_traced=queued_not_traced,
            )
        except Exception as exc:  # noqa: BLE001  # shutdown must never raise
            self._degrade(VOICE_ENDPOINT_FAILED, safe_reason.describe_exception(exc))
            return VoiceCloseReport(
                pace_thread_stopped=False,
                elapsed_s=time.monotonic() - start,
                queued_not_traced=0,
            )

    def _degrade(self, code: str, reason: str) -> None:
        with self._state_lock:
            self.degradation_counts[code] = self.degradation_counts.get(code, 0) + 1
            self.degradations.append(VoiceDegradation(code=code, reason=reason))
