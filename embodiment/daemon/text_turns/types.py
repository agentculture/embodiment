"""embodiment.daemon.text_turns.types — the limits, codes and records of typed turns.

Moved out of ``embodiment.daemon.text_turns`` unchanged; ``text_turns`` re-exports every name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from embodiment.audio.features import SAMPLE_RATE_HZ
from embodiment.voice import BYTES_PER_SAMPLE, DEFAULT_GATEWAY_URL, VoiceConfig

#: The gateway route the stt lane answers on (OpenAI-compatible, multipart).
TRANSCRIPTION_ROUTE = "/v1/audio/transcriptions"


#: Bounds one typed message (and one transcript run as a turn). A **judgement
#: call**: matches :data:`embodiment.voice.MAX_REPLY_CHARS`, the longest text
#: this package already treats as sane; bounds prompt size against a paste.
MAX_TEXT_CHARS = 4000


WAV_MIME = "audio/wav"


#: Bounds an uploaded clip's duration, in seconds. A **judgement call** on what a
#: clip is for — a spoken question or a short memo, not a recording session —
#: cut from 300 s to 60 s by t23 once the stt clock behind it was measured: it
#: bounds stt latency (see :data:`STT_DEADLINE_S`) and the memory one clip may
#: hold. The dashboard's recorder stops itself under it (``MAX_CLIP_SECONDS`` in
#: ``web/src/components/AudioControls.tsx``, pinned equal by a test).
MAX_CLIP_SECONDS = 60.0


#: The heaviest UNCOMPRESSED audio a client may upload, in bytes per second:
#: 48 kHz, 16-bit, stereo (a phone or desktop WAV at its native rate). The
#: gateway's own pcm16 mono 24 kHz is a quarter of it; compressed containers
#: (WebM/Opus, Ogg/Opus, MP4) are two orders smaller — 60 s of Opus is a few
#: hundred KB.
_HEAVIEST_UNCOMPRESSED_BYTES_PER_S = 48_000 * 2 * 2


#: Room for a WAV header and its optional chunks (``LIST``, ``fact``) beyond the
#: samples. The canonical header is 44 bytes; 64 KiB is generous for metadata
#: and still under 1% of the cap.
_CONTAINER_HEADROOM_BYTES = 64 * 1024


#: Bounds an uploaded clip's size in bytes, and is the ONLY bound for a
#: container whose duration cannot be read (WebM/MP4). Sized to hold
#: :data:`MAX_CLIP_SECONDS` of the heaviest uncompressed upload and no more:
#: 60 s * 192 000 B/s = 11.52 MB, plus the header headroom (11 585 536 B). The
#: old 16 MiB was sized for 300 s of pcm16 mono 24 kHz.
MAX_CLIP_BYTES = int(MAX_CLIP_SECONDS * _HEAVIEST_UNCOMPRESSED_BYTES_PER_S) + (
    _CONTAINER_HEADROOM_BYTES
)


#: Bounds the stt response body read. A transcript of :data:`MAX_CLIP_SECONDS`
#: of speech is far under this (a few KB); it only stops a hostile gateway.
MAX_TRANSCRIPT_BYTES = 256 * 1024


#: Bounds the audio ``speak_message`` returns: 120 s of pcm16 mono 24 kHz
#: (5.76 MB). A **judgement call** — a chat message read aloud is seconds.
MAX_SPEAK_AUDIO_BYTES = 120 * SAMPLE_RATE_HZ * BYTES_PER_SAMPLE


#: Seconds of transcription per second of audio on the local ``stt`` lane
#: (``ivrit-ai/whisper-large-v3-turbo``), MEASURED: the max of n = 28 synthetic
#: Hebrew clips of 1-8.8 s (median 0.314, p90 0.497, max 0.614), lapse l3 in
#: ``docs/live-test-results/2026-10-23-recall-gemma2.md``. The max, not the
#: median, because this sizes a deadline. Speed only, synthetic speech, clips
#: far shorter than the cap: a 60 s clip at this rate is an extrapolation.
#: Replaced ``_STT_ASSUMED_REALTIME_FACTOR = 10.0`` (an assumption, lapse l3).
STT_SECONDS_PER_AUDIO_SECOND = 0.614


#: Bounds the whole transcription call, connect to last body byte. Derived from
#: the quantity it bounds (lesson 1): the longest accepted clip at the measured
#: worst speed, plus 10 s for connect and model queueing (a **judgement call**):
#: 10 + 60 * 0.614 = 46.84 s.
STT_DEADLINE_S = 10.0 + MAX_CLIP_SECONDS * STT_SECONDS_PER_AUDIO_SECOND


#: Bounds one whole ``speak_message`` (every sentence's synthesis together).
#: A **judgement call**: a message of a few sentences at the voice's ~seconds
#: per call; synthesis stops and the audio so far is returned past this.
SPEAK_DEADLINE_S = 60.0


TEXT_TURN_FAILED = "text-turn-failed"


#: The conversation was not free within its bound (a voice turn held it): a
#: retryable 503 with nothing written. The daemon's own code
#: (``daemon.app.APP_TEXT_TURN_BUSY``, pinned equal by a test), so the page and
#: the ledger name the same thing.
TEXT_TURN_BUSY = "app-text-turn-busy"


TEXT_TURN_NO_SESSION = "text-turn-no-session"


TEXT_TURN_SESSION_FAILED = "text-turn-session-failed"


SPEAK_NO_TTS = "speak-no-tts"


SPEAK_TTS_FAILED = "speak-tts-failed"


SPEAK_NO_AUDIO = "speak-no-audio"


SPEAK_TRUNCATED = "speak-truncated"


CLIP_STT_FAILED = "clip-stt-failed"


CLIP_STT_MALFORMED = "clip-stt-malformed"


CLIP_EMPTY_TRANSCRIPT = "clip-empty-transcript"


# Refusal codes carry no degradation (a refusal is the caller's input, not a fault).
REFUSED_NOT_TEXT = "refused-not-text"


REFUSED_EMPTY = "refused-empty"


REFUSED_TEXT_TOO_LONG = "refused-text-too-long"


REFUSED_CLIP_TOO_BIG = "refused-clip-too-big"


REFUSED_CLIP_TOO_LONG = "refused-clip-too-long"


REFUSED_CLIP_UNSUPPORTED = "refused-clip-unsupported"


REFUSED_CLIP_UNREADABLE = "refused-clip-unreadable"


_MAX_DEGRADATIONS = 256


@dataclass(frozen=True)
class TextTurnsConfig:
    """Where the default stt/tts seams reach. ``api_key`` has ``repr=False``."""

    gateway_url: str = DEFAULT_GATEWAY_URL
    api_key: str = field(default="", repr=False)
    #: Sent as the ``model`` form field; empty omits it so the gateway uses its stt role.
    stt_model: str = ""
    #: Sent as ``language``; Gwen is Hebrew-only in v1.
    language: str = "he"
    voice: str = ""
    max_text_chars: int = MAX_TEXT_CHARS
    max_clip_bytes: int = MAX_CLIP_BYTES
    max_clip_seconds: float = MAX_CLIP_SECONDS
    stt_deadline: float = STT_DEADLINE_S
    speak_deadline: float = SPEAK_DEADLINE_S

    def voice_config(self) -> VoiceConfig:
        return VoiceConfig(gateway_url=self.gateway_url, api_key=self.api_key, voice=self.voice)


@dataclass(frozen=True)
class TextTurnResult:
    """A typed turn's outcome. ``reply`` is text; nothing was played."""

    ok: bool
    reply: str = ""
    code: str = ""
    http_status: int = 200
    #: The serial ``run_text_turn``'s result carried (``.turn_serial``), if any.
    turn_serial: Optional[int] = None
    #: Gwen chose silence (issue 90): ``ok``, no reply, nothing written as hers.
    silent: bool = False


@dataclass(frozen=True)
class SpeakResult:
    """``audio`` is a complete in-memory WAV (pcm16 mono 24 kHz) for the browser."""

    ok: bool
    audio: bytes = b""
    content_type: str = WAV_MIME
    sentences: int = 0
    truncated: bool = False
    code: str = ""
    http_status: int = 200


@dataclass(frozen=True)
class ClipProbe:
    """What the header said. ``duration_s`` is ``None`` when it cannot be read."""

    kind: str  # wav | ogg | webm | mp4 | mp3 | flac | unknown
    content_type: str
    extension: str
    duration_s: Optional[float]
    unreadable: bool = False


@dataclass(frozen=True)
class ClipResult:
    """A clip's outcome. ``transcript`` is text only; ``reply`` is the typed turn's."""

    ok: bool
    transcript: str = ""
    reply: str = ""
    duration_s: Optional[float] = None
    code: str = ""
    http_status: int = 200
    #: The serial of the typed turn the transcript ran as; ``None`` when none ran.
    turn_serial: Optional[int] = None


SttFn = Callable[[bytes, str, str], str]


TtsFn = Callable[[str, VoiceConfig], bytes]
