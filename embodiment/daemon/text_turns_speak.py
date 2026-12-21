"""embodiment.daemon.text_turns_speak — speaking a message, for ``TextTurns``.

Moved out of ``embodiment.daemon.text_turns`` unchanged; ``text_turns`` re-exports every name.
"""

from __future__ import annotations

from typing import Optional

from embodiment import safe_reason
from embodiment.daemon.text_turns_audio import pcm_to_wav
from embodiment.daemon.text_turns_types import (
    MAX_SPEAK_AUDIO_BYTES,
    REFUSED_EMPTY,
    REFUSED_NOT_TEXT,
    REFUSED_TEXT_TOO_LONG,
    SPEAK_NO_AUDIO,
    SPEAK_TRUNCATED,
    SPEAK_TTS_FAILED,
    SpeakResult,
)
from embodiment.voice import (
    BYTES_PER_SAMPLE,
    VoiceConfig,
    pause_after,
    shape_sentence,
    split_sentences,
    synthesize_pieces,
)


class _TextSpeak:
    """Methods of ``TextTurns``, moved here unchanged."""

    def speak_message(self, text: object) -> SpeakResult:
        """Synthesise *text* through the tts lane and return the audio. Writes nothing."""
        try:
            return self._speak_message(text)
        except Exception as exc:  # noqa: BLE001
            self._record(SPEAK_TTS_FAILED, safe_reason.describe_exception(exc))
            return SpeakResult(False, code=SPEAK_TTS_FAILED, http_status=502)

    def _speak_message(self, text: object) -> SpeakResult:
        if not isinstance(text, str):
            return SpeakResult(False, code=REFUSED_NOT_TEXT, http_status=400)
        if len(text.strip()) > self._config.max_text_chars:
            return SpeakResult(False, code=REFUSED_TEXT_TOO_LONG, http_status=413)
        sentences = split_sentences(text)
        if not sentences:
            return SpeakResult(False, code=REFUSED_EMPTY, http_status=400)
        synthesised = self._synthesise(sentences)
        if synthesised is None:
            return SpeakResult(False, code=SPEAK_TTS_FAILED, http_status=502)
        pcm, used, truncated = synthesised
        if not pcm:
            self._record(SPEAK_NO_AUDIO, "no sentence produced audio")
            return SpeakResult(False, code=SPEAK_NO_AUDIO, http_status=502)
        if truncated:
            self._record(SPEAK_TRUNCATED, f"spoke {used} of {len(sentences)} sentences")
        return SpeakResult(True, audio=pcm_to_wav(bytes(pcm)), sentences=used, truncated=truncated)

    def _synthesise(self, sentences: list[str]) -> Optional[tuple[bytearray, int, bool]]:
        """``(pcm, sentences used, truncated)``; ``None`` when the FIRST synthesis failed.

        Stops at the speak deadline, at the audio cap, or at a failed sentence
        once there is audio to return (truncated, never an error).
        """
        voice_config = self._config.voice_config()
        started = self._clock()
        pcm = bytearray()
        used = 0
        for index, sentence in enumerate(sentences):
            if self._clock() - started > self._config.speak_deadline:
                return pcm, used, True
            chunk = self._synthesise_one(sentence, voice_config)
            if chunk is None:
                return (pcm, used, True) if pcm else None
            # d7: faded edges and a pause between sentences, none after the last
            last = index == len(sentences) - 1
            chunk = shape_sentence(chunk, 0.0 if last else pause_after(sentence))
            room = MAX_SPEAK_AUDIO_BYTES - len(pcm)
            if len(chunk) > room:
                pcm += bytes(chunk[: room - room % BYTES_PER_SAMPLE])
                return pcm, used, True
            pcm += chunk
            used += 1
        return pcm, used, False

    def _synthesise_one(self, sentence: str, voice_config: VoiceConfig) -> Optional[bytes]:
        """One sentence's pcm, or ``None`` (recorded) when the tts lane gave none."""
        try:
            chunk = synthesize_pieces(self._tts, sentence, voice_config)  # d7: a colon pauses
        except Exception as exc:  # noqa: BLE001
            self._record(SPEAK_TTS_FAILED, safe_reason.describe_exception(exc))
            return None
        if not isinstance(chunk, (bytes, bytearray)) or not chunk:
            self._record(SPEAK_TTS_FAILED, "tts returned no audio bytes")
            return None
        return bytes(chunk)
