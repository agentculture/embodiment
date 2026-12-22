"""embodiment.voice.speak — Voice's synthesis loop and publishing.

Moved out of :mod:`embodiment.voice` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Round 4, defect 3 (the spoken/unspoken state):

3. **A dashboard could show text nobody heard.** ``_publish_reply`` still
   publishes the reply text BEFORE synthesis (that decision is unchanged —
   see criterion 2), so a viewer has no way to tell a reply that later
   failed TTS entirely from one that was actually voiced. :meth:`Voice._speak`
   now ALSO publishes one small ``state`` event
   (``{"component": "voice", "status": "spoken" | "unspoken"}``, matching
   :mod:`embodiment.bus`'s own ``state`` kind contract) once the outcome is
   known — ``"spoken"`` when at least one sentence reached ``endpoint.play()``,
   ``"unspoken"`` when none did (TTS failed outright before any audio was
   queued). Counts only, never text; a missing/raising bus is the same
   already-recorded degradation as the reply publish, so this never
   double-records "no bus" for one ``speak()`` call.

"""

from __future__ import annotations

import time
from typing import Any

from embodiment import safe_reason
from embodiment.voice.prefetch import head_pause, head_split
from embodiment.voice.synth import (
    VoiceReadTimeoutError,
    VoiceRedirectRefusedError,
    sentence_audio_cap,
)
from embodiment.voice.text import pause_after, shape_sentence, synthesize_pieces
from embodiment.voice.vocab import (
    VOICE_BARGE_IN,
    VOICE_ENDPOINT_FAILED,
    VOICE_NO_BUS,
    VOICE_PUBLISH_FAILED,
    VOICE_TTS_FAILED,
    VOICE_TTS_MALFORMED,
    VOICE_TTS_OVERSIZE,
    VOICE_TTS_READ_TIMEOUT,
    VOICE_TTS_REDIRECT_REFUSED,
    SpeakResult,
    _SpeakProgress,
)


class _VoiceSpeak:
    """The sentence loop and reply/state publishing (mixin of :class:`Voice`)."""

    def _speak(self, text: str, *, published: bool) -> SpeakResult:
        # Captured ONCE, here, for the whole call — see the module docstring's
        # "Two seams the daemon needed" section: a set_endpoint() landing
        # mid-call must not split one utterance across two endpoints.
        endpoint = self._current_endpoint()
        sentences = self._whole_or_split(text)
        total = len(sentences)
        progress = _SpeakProgress()
        interrupted = False
        head = self._take_head_cut()  # EMBODIMENT_SPOKEN_STREAM: a short first piece

        for index, sentence in enumerate(sentences):
            if self._interrupted.is_set():
                interrupted = True
                break
            last = index == len(sentences) - 1
            if not self._say_sentence(endpoint, sentence, last, progress, head and index == 0):
                interrupted = True
                break

        queued = progress.queued
        first_play_at = progress.first_play_at
        tts_degraded = progress.tts_degraded
        dropped = total - queued
        samples_discarded = 0
        if interrupted:
            self.prefetch_clear()  # nothing prepared for this reply is wanted any more
            with self._state_lock:
                samples_discarded = self._last_discarded_samples
            self._degrade(
                VOICE_BARGE_IN,
                f"dropped {dropped} of {total} sentences on barge-in",
            )

        with self._state_lock:
            queued_not_traced = self.queued_not_traced

        self._publish_voice_state(spoken=queued > 0)

        return SpeakResult(
            sentences_total=total,
            sentences_queued=queued,
            sentences_dropped=dropped,
            interrupted=interrupted,
            samples_discarded=samples_discarded,
            queued_not_traced=queued_not_traced,
            tts_degraded=tts_degraded,
            published=published,
            first_play_at=first_play_at,
            first_synth_at=progress.first_synth_at,
            first_synth_started_at=progress.first_synth_started_at,
            queued_text=" ".join(progress.queued_text),
            synth_pieces=progress.pieces,
            first_piece_chars=progress.first_piece_chars,
            first_piece_synth_s=progress.first_piece_synth_s,
        )

    def _say_sentence(
        self, endpoint: Any, sentence: str, last: bool, progress: _SpeakProgress, head: bool
    ) -> bool:
        """Synthesize and queue one sentence; False when a barge-in stopped it.

        With *head* (the first sentence of a streamed spoken turn) a long sentence is cut at
        its first semicolon or colon and the head is queued first, with no pause added after
        it, so the first synthesis call is short (:func:`head_split`)."""
        counted = False
        if head:
            first, rest = head_split(sentence)
            if rest:
                pcm = self._sentence_pcm(first, progress)
                if pcm and self._interrupted.is_set():
                    return False
                if pcm:
                    counted = self._play_sentence(
                        endpoint, shape_sentence(pcm, head_pause(first)), progress, text=first
                    )
                sentence = rest
        pcm = self._sentence_pcm(sentence, progress)
        if not pcm:
            return True
        pcm = shape_sentence(pcm, 0.0 if last else pause_after(sentence))  # d7
        if self._interrupted.is_set():
            return False
        self._play_sentence(endpoint, pcm, progress, count=not counted, text=sentence)
        return True

    def _sentence_pcm(self, sentence: str, progress: _SpeakProgress) -> bytes:
        """Synthesize one sentence; ``b""`` means "nothing to play".

        Every synthesis fault is folded into one degradation record and
        latches ``progress.tts_degraded`` so the remaining sentences skip the
        synthesizer entirely. Never raises.
        """
        if progress.tts_degraded:
            return b""
        try:
            pcm = synthesize_pieces(self._timed_synthesize(progress), sentence, self._config)
        except VoiceReadTimeoutError as exc:
            # Named ahead of the generic case (round 4) — a distinct
            # fault from an outright failure (lesson 4).
            progress.tts_degraded = True
            self._degrade(VOICE_TTS_READ_TIMEOUT, safe_reason.describe_exception(exc))
            return b""
        except VoiceRedirectRefusedError as exc:
            progress.tts_degraded = True
            self._degrade(VOICE_TTS_REDIRECT_REFUSED, safe_reason.describe_exception(exc))
            return b""
        except Exception as exc:  # noqa: BLE001  # fold every OTHER synth failure the same way
            progress.tts_degraded = True
            self._degrade(VOICE_TTS_FAILED, safe_reason.describe_exception(exc))
            return b""
        return self._bound_pcm(pcm, progress, sentence)

    def _bound_pcm(self, pcm: object, progress: _SpeakProgress, sentence: str = "") -> bytes:
        """Validate and cap what the synthesizer returned.

        A non-bytes return is a synthesis fault (latches, like a raise); an
        oversize return is truncated to the configured cap and recorded, but
        the reply goes on.
        """
        if not isinstance(pcm, (bytes, bytearray)):
            progress.tts_degraded = True
            self._degrade(
                VOICE_TTS_MALFORMED,
                f"synthesize() returned {safe_reason.safe_label(type(pcm).__name__)}" ", not bytes",
            )
            return b""
        pcm = bytes(pcm)
        cap = sentence_audio_cap(sentence, self._config)
        if len(pcm) > cap:
            self._degrade(
                VOICE_TTS_OVERSIZE,
                f"{len(pcm)} bytes truncated to {cap}",
            )
            pcm = pcm[:cap]
        return pcm

    def _play_sentence(
        self,
        endpoint: Any,
        pcm: bytes,
        progress: _SpeakProgress,
        *,
        count: bool = True,
        text: str = "",
    ) -> bool:
        """Hand one sentence's pcm to *endpoint* and, on success, trace it.

        A ``play()`` that raises is recorded and the sentence is dropped —
        it is neither counted as queued nor paced. *count* is False for the rest of a
        sentence whose cut head was already counted. True when it was queued.
        """
        if not progress.breathed:  # the spoken stream's breath, before a call's first audio
            progress.breathed = True
            pcm = self._breath() + pcm
        try:
            endpoint.play(pcm)
        except Exception as exc:  # noqa: BLE001  # endpoint promised never to raise; degrade anyway
            self._degrade(VOICE_ENDPOINT_FAILED, safe_reason.describe_exception(exc))
            return False
        self._breath_due = True

        if progress.first_play_at is None:
            progress.first_play_at = time.monotonic()
        if count:
            progress.queued += 1
        if text:
            progress.queued_text.append(text)
        self._enqueue_pace(pcm)
        return True

    def _publish_reply(self, text: str) -> bool:
        if self._bus is None:
            self._degrade(VOICE_NO_BUS, "no bus configured; reply not published")
            return False
        try:
            event = self._bus.publish("reply", {"text": text})
        except (
            Exception
        ) as exc:  # noqa: BLE001  # an injected bus is not trusted to keep its own contract
            self._degrade(VOICE_PUBLISH_FAILED, safe_reason.describe_exception(exc))
            return False
        return event is not None

    def _publish_voice_state(self, *, spoken: bool) -> bool:
        """Round 4, defect 3: a second, small event once the outcome is known.

        ``_publish_reply`` still runs FIRST, before synthesis — that decision
        (criterion 2) is unchanged. This publishes ``kind="state"``,
        ``{"component": "voice", "status": "spoken" | "unspoken"}`` (matches
        :mod:`embodiment.bus`'s own ``state`` field contract) so a dashboard
        viewer can tell a reply that was actually voiced from one that
        published its text but never reached the speaker (TTS down
        entirely). Counts only — never the reply text. A missing bus is NOT
        recorded again here: :meth:`_publish_reply` already recorded
        :data:`VOICE_NO_BUS` once for this call (lesson 8 — one record, not
        two, for the SAME underlying cause). A bus that raises HERE — even
        one that accepted the ``reply`` publish fine — is a genuinely new,
        independent failure and is recorded (never silently swallowed —
        lesson 3).
        """
        if self._bus is None:
            return False
        try:
            event = self._bus.publish(
                "state", {"component": "voice", "status": "spoken" if spoken else "unspoken"}
            )
        except (
            Exception
        ) as exc:  # noqa: BLE001  # an injected bus is not trusted to keep its own contract
            self._degrade(VOICE_PUBLISH_FAILED, safe_reason.describe_exception(exc))
            return False
        return event is not None
