"""embodiment.daemon.text_turns — typed turns, speak-a-message and clip transcription (t14).

What this module is
--------------------
The three handlers the chat page's routes (t10) call, with every outside
thing an injected seam so the module has no daemon, no socket and no disk:

- :meth:`TextTurns.handle_text` — a typed turn. It joins the daemon's CURRENT
  session (operator decision c58: same session, same transcript log as a
  spoken turn), runs the injected ``run_text_turn`` and returns the reply as
  TEXT. It never reaches an audio endpoint: no ``play()``, no ``Voice``.
- :meth:`TextTurns.speak_message` — the per-message speak button. Synthesises
  the message through the gateway's tts lane and RETURNS the audio (a WAV
  built in memory) for the requesting browser. Nothing is written anywhere.
- :meth:`TextTurns.handle_clip` — a recorded or uploaded clip. Checked against
  a byte cap and a duration cap BEFORE transcription, transcribed in memory
  through ``POST /v1/audio/transcriptions``, then run as a typed turn.

Seams (all injected; defaults talk to the gateway named by the config)
------------------------------------------------------------------------
- ``run_text_turn(text) -> str | object with .spoken`` — the daemon's text-only
  turn (recall, ``senses``, no speaker). It must NOT add to the session: this
  module does ``session.add_user`` before and ``session.add_assistant`` after,
  so the explicit-ask path and the transcript log see a typed turn exactly as
  they see a spoken one.
- ``session`` — the daemon's session, or a zero-argument callable returning it
  (the daemon creates it lazily). ``None`` runs the turn sessionless, recorded.
- ``tts(sentence, VoiceConfig) -> pcm16 mono 24 kHz bytes`` — :data:`embodiment.voice.SynthesizeFn`.
- ``stt(audio, filename, content_type) -> transcript str``.
- ``record(code, reason)`` — the daemon's degradation sink (C3). Every
  degradation here is also kept on :attr:`TextTurns.degradations`.
- ``hold_conversation() -> bool`` / ``release_conversation()`` — the daemon's
  conversation, taken with a bound BEFORE the user turn is written and held
  until the assistant turn is. ``False`` is busy: a retryable 503
  (:data:`TEXT_TURN_BUSY`), recorded, and NOTHING written to the session.
  Both ``None`` runs ungated.

Results, not exceptions
------------------------
Nothing here raises. Each handler returns a frozen result carrying ``ok``, a
``code`` (empty on success) and an ``http_status`` hint the route may use
(413 over a cap, 415 unsupported, 400 malformed, 502 upstream, 503 no lane).

How a clip's duration is known without a dependency
-----------------------------------------------------
:func:`probe_clip` reads only the container header, in memory, stdlib only:
WAV through :mod:`wave`; Ogg (Opus/Vorbis) from the last page's granule
position. WebM and MP4, which is what browsers' ``MediaRecorder`` usually
produces, write no trustworthy duration while streaming, so for those the
duration is UNKNOWN and the hard bound is :data:`MAX_CLIP_BYTES` alone (plus a
caller-declared duration, which can only refuse MORE). That is a real weakness,
stated in the result (``duration_s=None``) and not hidden.

Privacy: this module never writes audio itself. The clip lives in a ``bytes``
object for the length of one call; this module imports no ``tempfile`` and opens
no file, and a test pins both. Since d10 the clip is handed, before
transcription, to the injected recording store (:mod:`embodiment.daemon.recordings`),
the one place audio is written.
"""

from __future__ import annotations

from embodiment.audio.features import SAMPLE_RATE_HZ  # noqa: F401
from embodiment.voice import BYTES_PER_SAMPLE, pause_after  # noqa: F401

# isort: off
from embodiment.daemon.text_turns.types import CLIP_EMPTY_TRANSCRIPT, CLIP_STT_FAILED  # noqa: F401
from embodiment.daemon.text_turns.types import CLIP_STT_MALFORMED, ClipProbe  # noqa: F401
from embodiment.daemon.text_turns.types import ClipResult, MAX_CLIP_BYTES  # noqa: F401
from embodiment.daemon.text_turns.types import MAX_CLIP_SECONDS  # noqa: F401
from embodiment.daemon.text_turns.types import MAX_SPEAK_AUDIO_BYTES, MAX_TEXT_CHARS  # noqa: F401
from embodiment.daemon.text_turns.types import MAX_TRANSCRIPT_BYTES  # noqa: F401
from embodiment.daemon.text_turns.types import REFUSED_CLIP_TOO_BIG  # noqa: F401
from embodiment.daemon.text_turns.types import REFUSED_CLIP_TOO_LONG  # noqa: F401
from embodiment.daemon.text_turns.types import REFUSED_CLIP_UNREADABLE  # noqa: F401
from embodiment.daemon.text_turns.types import REFUSED_CLIP_UNSUPPORTED  # noqa: F401
from embodiment.daemon.text_turns.types import REFUSED_EMPTY, REFUSED_NOT_TEXT  # noqa: F401
from embodiment.daemon.text_turns.types import REFUSED_TEXT_TOO_LONG  # noqa: F401
from embodiment.daemon.text_turns.types import SPEAK_DEADLINE_S, SPEAK_NO_AUDIO  # noqa: F401
from embodiment.daemon.text_turns.types import SPEAK_NO_TTS, SPEAK_TRUNCATED  # noqa: F401
from embodiment.daemon.text_turns.types import SPEAK_TTS_FAILED, STT_DEADLINE_S  # noqa: F401
from embodiment.daemon.text_turns.types import STT_SECONDS_PER_AUDIO_SECOND  # noqa: F401
from embodiment.daemon.text_turns.types import SpeakResult, SttFn, TEXT_TURN_BUSY  # noqa: F401
from embodiment.daemon.text_turns.types import TEXT_TURN_FAILED, TEXT_TURN_NO_SESSION  # noqa: F401
from embodiment.daemon.text_turns.types import TEXT_TURN_SESSION_FAILED  # noqa: F401
from embodiment.daemon.text_turns.types import TRANSCRIPTION_ROUTE, TextTurnResult  # noqa: F401
from embodiment.daemon.text_turns.types import TextTurnsConfig, TtsFn, WAV_MIME  # noqa: F401
from embodiment.daemon.text_turns.types import _CONTAINER_HEADROOM_BYTES  # noqa: F401
from embodiment.daemon.text_turns.types import _HEAVIEST_UNCOMPRESSED_BYTES_PER_S  # noqa: F401
from embodiment.daemon.text_turns.types import _MAX_DEGRADATIONS  # noqa: F401
from embodiment.daemon.text_turns.audio import _client_stamp, _multipart, _probe_ogg  # noqa: F401
from embodiment.daemon.text_turns.audio import _probe_wav, _turn_serial  # noqa: F401
from embodiment.daemon.text_turns.audio import http_transcribe, pcm_to_wav  # noqa: F401
from embodiment.daemon.text_turns.audio import probe_clip  # noqa: F401
from embodiment.daemon.text_turns.service import TextTurns  # noqa: F401

# isort: on

__all__ = [
    "TRANSCRIPTION_ROUTE",
    "MAX_TEXT_CHARS",
    "MAX_CLIP_BYTES",
    "MAX_CLIP_SECONDS",
    "MAX_TRANSCRIPT_BYTES",
    "MAX_SPEAK_AUDIO_BYTES",
    "STT_DEADLINE_S",
    "STT_SECONDS_PER_AUDIO_SECOND",
    "SPEAK_DEADLINE_S",
    "TEXT_TURN_FAILED",
    "TEXT_TURN_BUSY",
    "TEXT_TURN_NO_SESSION",
    "TEXT_TURN_SESSION_FAILED",
    "SPEAK_NO_TTS",
    "SPEAK_TTS_FAILED",
    "SPEAK_NO_AUDIO",
    "SPEAK_TRUNCATED",
    "CLIP_STT_FAILED",
    "CLIP_STT_MALFORMED",
    "CLIP_EMPTY_TRANSCRIPT",
    "TextTurnsConfig",
    "TextTurnResult",
    "SpeakResult",
    "ClipResult",
    "ClipProbe",
    "TextTurns",
    "probe_clip",
    "http_transcribe",
    "pcm_to_wav",
]


# ── clip header probing (stdlib, in memory) ─────────────────────────────────


# ── the default stt seam ────────────────────────────────────────────────────


# ── the handlers ────────────────────────────────────────────────────────────
