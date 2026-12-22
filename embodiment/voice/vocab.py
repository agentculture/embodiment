"""embodiment.voice.vocab — the voice's constants, degradation codes and value types.

Moved out of :mod:`embodiment.voice` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Naming: "queued", not "delivered"
------------------------------------
:attr:`SpeakResult.sentences_queued` (renamed from an earlier
``sentences_delivered``) counts sentences handed successfully to
``endpoint.play()`` — which, per the paragraph above, is NOT the same as
having been heard. Whether a queued sentence was actually, audibly delivered
is only knowable through the paced trace (:attr:`Voice.feature_frames`) and
:attr:`Voice.queued_not_traced`, which is exactly why the rename exists: a
field called "delivered" that only meant "queued" was the shape of the
defect this round fixes, so it does not get to keep that name.

Degradation vocabulary (C3 — never raise, always record)
------------------------------------------------------------
- :data:`VOICE_TTS_FAILED` — the synthesis call raised. Recorded exactly ONCE
  per :meth:`Voice.speak` call (the loop stops trying to synthesize further
  sentences once one has failed — a bounded cost, not a record-storm), never
  with the sentence text in the reason (lesson 5).
- :data:`VOICE_TTS_MALFORMED` — the injected :data:`SynthesizeFn` returned
  something other than ``bytes``/``bytearray`` without raising. Same
  once-per-call, stop-trying treatment as :data:`VOICE_TTS_FAILED`.
- :data:`VOICE_TTS_OVERSIZE` — one sentence's synthesized audio exceeded
  :data:`MAX_SENTENCE_AUDIO_BYTES` and was truncated — bounds the pacing
  buffer (and memory) against a misbehaving synthesizer, independent of the
  TEXT-length bounds :func:`split_sentences` already applies.
- :data:`VOICE_ENDPOINT_FAILED` — ``play``, ``stop_playback`` or ``playing``
  raised, despite the endpoint's own contract to never do so; this module
  still does not trust that promise blindly.
- :data:`VOICE_BARGE_IN` — a barge-in dropped one or more un-synthesized or
  un-queued sentences. The reason names ONLY the count and total, never any
  sentence text.
- :data:`VOICE_PACE_STALLED` — the pacing buffer held audio for longer than
  :meth:`Voice._pace_stall_limit_ticks` consecutive slices while the endpoint
  never once reported ``playing``; the remainder is dropped and counted
  rather than held forever (nothing here may block without a deadline —
  lesson 2). Round 4: this bound is now derived from ``config.speech_deadline``
  (one sentence's synthesis budget) rather than the old fixed 2 s — see "The
  stall bound is one sentence's gap" below.
- :data:`VOICE_NO_BUS` — no bus was configured, so the reply text could not be
  published as an event.
- :data:`VOICE_PUBLISH_FAILED` — the injected bus's own ``publish`` raised.

No speech in a record (lesson 5)
---------------------------------
Every degradation reason built here is a fixed template plus integers (counts,
lengths) or :func:`embodiment.safe_reason.describe_exception`'s output — never
the reply text, a sentence, or the gateway API key. The key is read only into
an HTTP ``Authorization`` header inside :func:`http_synthesize`'s request
object; it is never interpolated into a URL, a log line or an exception.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from embodiment.audio.features import SAMPLE_RATE_HZ

#: The gateway route this module POSTs to. pcm16 mono 24 kHz in, per CLAUDE.md.
SPEECH_ROUTE = "/v1/audio/speech"


#: Mirrors :mod:`embodiment.realtime.client`'s own default origin (that module's
#: ``_DEFAULT_GATEWAY`` is private, so the value is restated here rather than
#: imported — same rig, same default, independently owned constants).
DEFAULT_GATEWAY_URL = "http://localhost:8001"


#: Hard cap on the whole reply before splitting. A **judgement call**: no
#: measured spoken reply in this package's live-test evidence approaches this;
#: it exists to bound the cost of a pathological or hostile input, not to
#: constrain a normal one.
MAX_REPLY_CHARS = 4000


#: Hard cap on one sentence handed to synthesis. A **judgement call**: keeps
#: one HTTP call's body small and bounds one synthesized chunk's memory.
MAX_SENTENCE_CHARS = 500


#: Hard cap on how many sentences one reply is split into. A **judgement
#: call**: a reply needing more than this is almost certainly not natural
#: speech (e.g. a wall of single-character "sentences" from repeated
#: delimiters) and is truncated rather than turned into hundreds of HTTP calls.
MAX_SENTENCES = 64


#: pcm16 mono: 2 bytes per sample. Matches
#: :data:`embodiment.audio.endpoint.SAMPLE_WIDTH_BYTES`; restated here rather
#: than imported, since this module otherwise has no reason to import
#: ``embodiment.audio.endpoint`` (it only duck-types the endpoint — see the
#: module docstring's seams section).
BYTES_PER_SAMPLE = 2


#: Hard cap on ONE sentence's synthesized audio, in bytes. A **judgement
#: call**: 10 s of pcm16 mono 24 kHz — bounds the pacing buffer (round 2)
#: against a misbehaving :data:`SynthesizeFn` that returns an unreasonably
#: long clip for one short sentence, independent of the TEXT-length bounds
#: above.
MAX_SENTENCE_AUDIO_BYTES = 10 * SAMPLE_RATE_HZ * BYTES_PER_SAMPLE


#: The most audio one character of text can need, in seconds: twice the slowest rate measured
#: on this rig's tts lane (2026-10-26: 0.035-0.047 s per character in Hebrew over n = 5
#: paragraphs, 0.052-0.053 in English over n = 3 sentences). The 10 s floor above was a
#: judgement call sized for spoken replies; a library paragraph read aloud can be one long
#: sentence, and at the floor it was cut mid-word at exactly 10.00 s (the operator's phone,
#: embodiment#107 t9). :func:`sentence_audio_cap` derives the cap from the sentence (lesson 1).
MAX_AUDIO_S_PER_CHAR = 0.12


#: Chunk size :func:`_read_bounded` requests per ``read()`` call. A
#: **judgement call**: large enough that a healthy response streams without
#: excessive syscall overhead, small enough that no single ``read()`` call
#: can be asked for more than this many bytes at once (bounds the worst case
#: a single call can block for, alongside the per-socket timeout).
READ_CHUNK_BYTES = 8192


#: A conservative FLOOR on how fast a genuinely healthy TTS byte stream
#: should arrive once bytes start flowing at all. A **judgement call**: well
#: below true real-time rate (pcm16 mono 24 kHz = 48000 B/s of playable
#: audio), since a synthesiser typically renders faster than real time and
#: sends the whole clip in a burst rather than trickling it out at exactly
#: playback speed — this floor exists only to catch a gateway that has
#: effectively stopped (or is deliberately dribbling), not to demand
#: real-time streaming. See :func:`_read_deadline`.
MIN_TTS_STREAM_BYTES_PER_S = 8000


#: The barge-in acceptance bound (criterion 1) — see the module docstring's
#: "barge-in bound is a clock" section for what this actually bounds.
#: Documented here so a test asserts against the named constant, not a bare
#: literal.
BARGE_IN_BOUND_S = 0.2


#: Bound on how many :class:`~embodiment.audio.features.FeatureExtractor`
#: frames :class:`Voice` retains on :attr:`Voice.feature_frames`. A
#: **judgement call**: one reply rarely produces more than a few dozen ~33 ms
#: blocks; this bounds memory against a pathological long reply without
#: dropping anything a normal utterance would produce.
MAX_FEATURE_FRAMES = 2048


#: How much queued pcm the pacing thread feeds per tick, and how long it
#: sleeps between ticks. Dictated by round 2's brief ("feed 20 ms of the
#: queued pcm every 20 ms"), not a value this module chose freely.
PACE_SLICE_S = 0.02


PACE_SLICE_SAMPLES = int(SAMPLE_RATE_HZ * PACE_SLICE_S)


PACE_SLICE_BYTES = PACE_SLICE_SAMPLES * BYTES_PER_SAMPLE


#: FLOOR on how many consecutive pacing ticks may see the endpoint report
#: ``playing=False`` (or raise) while the pacing buffer is non-empty before
#: the remainder is dropped and counted as :data:`VOICE_PACE_STALLED`. Round
#: 4: the actual bound a running :class:`Voice` applies is
#: :meth:`Voice._pace_stall_limit_ticks`, derived per-instance from
#: ``config.speech_deadline`` (see that method) — this constant is only the
#: floor for a config with an unusually small ``speech_deadline``. A
#: **judgement call**: 100 ticks * 20 ms = 2 s.
PACE_STALL_TICKS = 100


# ── the degradation vocabulary (C3) ─────────────────────────────────────────

VOICE_TTS_FAILED = "voice-tts-failed"


#: :func:`SynthesizeFn` returned a value that is not ``bytes``/``bytearray`` —
#: a broken injected synthesizer, never a network fault. Found attacking this
#: module: a non-exception, non-bytes return used to be silently dropped with
#: nothing recorded (lesson 3).
VOICE_TTS_MALFORMED = "voice-tts-malformed"


#: One sentence's audio exceeded :data:`MAX_SENTENCE_AUDIO_BYTES` and was
#: truncated before queueing.
VOICE_TTS_OVERSIZE = "voice-tts-oversize"


#: The response body read past its total deadline (round 4) — a gateway
#: dribbling bytes just under the per-socket timeout, distinguished from the
#: generic :data:`VOICE_TTS_FAILED` so a host can tell them apart.
VOICE_TTS_READ_TIMEOUT = "voice-tts-read-timeout"


#: The gateway answered with a redirect and :class:`_NoRedirectHandler`
#: refused to follow it, so the bearer key never left the configured origin
#: (round 4).
VOICE_TTS_REDIRECT_REFUSED = "voice-tts-redirect-refused"


VOICE_ENDPOINT_FAILED = "voice-endpoint-failed"


#: Preparing a sentence ahead of speech failed (``EMBODIMENT_SPOKEN_STREAM``); it is
#: synthesized when spoken, as before.
VOICE_PREFETCH_FAILED = "voice-prefetch-failed"


VOICE_BARGE_IN = "voice-barge-in-dropped"


#: The pacing buffer stalled — see :data:`PACE_STALL_TICKS`.
VOICE_PACE_STALLED = "voice-pace-stalled"


VOICE_NO_BUS = "voice-no-bus"


VOICE_PUBLISH_FAILED = "voice-publish-failed"


@dataclass(frozen=True)
class VoiceDegradation:
    """One recorded, host-visible transition (C3). See the vocabulary above."""

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class VoiceConfig:
    """What one :class:`Voice` synthesizes under.

    ``api_key`` carries ``repr=False`` — the same discipline
    :class:`embodiment.realtime.client.RealtimeConfig` uses — so a dataclass's
    free repr (in a log, a debugger, a traceback) cannot leak it.
    """

    gateway_url: str = DEFAULT_GATEWAY_URL
    api_key: str = field(default="", repr=False)
    voice: str = ""
    #: Bounds the ``POST /v1/audio/speech`` call. A **judgement call**: no live
    #: measurement of this route exists yet (t21 gets one); 10 s is generous
    #: headroom for a short-sentence TTS call while still bounding a hung
    #: connection.
    speech_deadline: float = 10.0
    max_reply_chars: int = MAX_REPLY_CHARS
    max_sentence_chars: int = MAX_SENTENCE_CHARS
    max_sentences: int = MAX_SENTENCES
    max_sentence_audio_bytes: int = MAX_SENTENCE_AUDIO_BYTES
    #: Audio seconds one character may need; with the floor above, :func:`sentence_audio_cap`.
    max_audio_s_per_char: float = MAX_AUDIO_S_PER_CHAR


@dataclass(frozen=True)
class SpeakResult:
    """What one :meth:`Voice.speak` call actually did. Never raises; always returned.

    ``sentences_queued`` counts sentences successfully handed to
    ``endpoint.play()`` — NOT sentences a listener actually heard; see the
    module docstring's "Naming" section. ``queued_not_traced`` is a snapshot
    of :attr:`Voice.queued_not_traced` at the moment this result was built —
    it can still grow after ``speak()`` returns (a later barge-in, or the
    pacing thread finishing a drop it started), so a caller that wants the
    live number reads :meth:`Voice.status` instead.

    ``first_play_at`` is ``time.monotonic()`` at the FIRST successful
    ``endpoint.play()`` of this call, or ``None`` when nothing was ever
    queued (every sentence dropped, a barge-in before the first one, an empty
    reply). It is the earliest moment this module can honestly claim audio
    left for the device — not the moment a listener heard it, which nothing
    in this process can observe — and it exists because the daemon's
    acceptance criterion is measured from end-of-speech to *first reply
    audio*. Monotonic, so it is comparable only within one process run.
    """

    sentences_total: int
    sentences_queued: int
    sentences_dropped: int
    interrupted: bool
    samples_discarded: int
    queued_not_traced: int
    tts_degraded: bool
    published: bool
    first_play_at: Optional[float] = None
    #: When the first piece's synthesis returned (monotonic), how many pieces were
    #: synthesized, and the first piece's length and synthesis seconds. Not in
    #: :meth:`to_dict`; the daemon puts them on a turn's record when it streams.
    first_synth_at: Optional[float] = None
    first_synth_started_at: Optional[float] = None
    #: The text of the pieces actually queued to the endpoint (a cut head alone, when a
    #: barge-in stopped the rest). Not in :meth:`to_dict`.
    queued_text: str = ""
    synth_pieces: int = 0
    first_piece_chars: Optional[int] = None
    first_piece_synth_s: Optional[float] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "sentences_total": self.sentences_total,
            "sentences_queued": self.sentences_queued,
            "sentences_dropped": self.sentences_dropped,
            "interrupted": self.interrupted,
            "samples_discarded": self.samples_discarded,
            "queued_not_traced": self.queued_not_traced,
            "tts_degraded": self.tts_degraded,
            "first_play_at": self.first_play_at,
            "published": self.published,
        }


@dataclass(frozen=True)
class VoiceCloseReport:
    """What :meth:`Voice.close` actually did. Never raises; always returned (lesson 6)."""

    pace_thread_stopped: bool
    elapsed_s: float
    queued_not_traced: int

    def to_dict(self) -> dict[str, object]:
        return {
            "pace_thread_stopped": self.pace_thread_stopped,
            "elapsed_s": self.elapsed_s,
            "queued_not_traced": self.queued_not_traced,
        }


#: A synthesis call: one sentence and the config it runs under, in; pcm16 mono
#: 24 kHz bytes out. Raises on failure — :class:`Voice` is the ONE place that
#: catches it (lesson 8: one code path) and folds it into a recorded
#: degradation via :func:`embodiment.safe_reason.describe_exception`.
SynthesizeFn = Callable[[str, VoiceConfig], bytes]


@dataclass
class _SpeakProgress:
    """Per-call bookkeeping shared by :meth:`Voice._speak` and its helpers.

    ``tts_degraded`` is the latch: once synthesis has raised or returned
    something that is not bytes, no further sentence of this reply is sent
    to the synthesizer (one degradation record per reply, not per sentence).
    Truncation (:data:`VOICE_TTS_OVERSIZE`) records but does not latch.
    """

    queued: int = 0
    first_play_at: Optional[float] = None
    tts_degraded: bool = False
    pieces: int = 0
    breathed: bool = False
    queued_text: list[str] = field(default_factory=list)
    first_synth_started_at: Optional[float] = None
    first_synth_at: Optional[float] = None
    first_piece_chars: Optional[int] = None
    first_piece_synth_s: Optional[float] = None
