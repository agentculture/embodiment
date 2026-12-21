"""embodiment.daemon.app.dx.spoken — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The spoken stream and spoken thinking switches as one turn sees them
(:mod:`embodiment.daemon.spoken_stream` says what each does and what it does not). Off, every
method here leaves the turn exactly as it was: the completion's role block is the one it had,
nothing is prepared, the voice is never armed, and the turn's record has no new field.
"""

from __future__ import annotations

import contextlib
from typing import Any, Iterator, Optional

from embodiment import mesh_tools
from embodiment.daemon import barge_decider as barge_decider_module
from embodiment.daemon import spoken_stream as spoken_stream_module
from embodiment.daemon.app.codes import _elapsed_ms
from embodiment.daemon.app.turns import _ChatTarget, _VoiceTurn
from embodiment.voice import split_sentences


class _SpokenMixin:
    """DaemonApp: the spoken stream and spoken thinking."""

    @contextlib.contextmanager
    def _completion_block(
        self, target: _ChatTarget, path: str, translation: Optional[Any]
    ) -> Iterator[None]:
        """The role block one completion runs in: typed turns stream (d5); a spoken one
        streams with the spoken stream on (not translated), and goes without thinking with
        the spoken thinking switch set to off."""
        holder = self._role_holder
        if path != "voice":
            with holder.using(target.role, target.deadline, stream=path == "typed"):
                yield
            return
        kwargs = (
            dict(spoken_stream_module.NO_THINKING) if self._config.spoken_thinking_off else None
        )
        turn = self._voice_turn_here()
        speech = self._streamed_speech(turn, translation)
        sink = self._spoken_sink(turn, translation, speech)
        try:
            with (
                holder.using(
                    target.role, target.deadline, stream=sink is not None, template_kwargs=kwargs
                ),
                holder.streaming(sink) if sink is not None else contextlib.nullcontext(),
            ):
                yield
        finally:
            # Also when the completion raised: the streamed speaker must be ended either way.
            if sink is not None and turn is not None and turn.first_sentence_at is None:
                turn.first_sentence_at = sink.first_sentence_at
            if speech is not None and turn is not None:
                self._end_stream(turn, speech)

    def _streamed_speech(
        self, turn: Optional[_VoiceTurn], translation: Optional[Any]
    ) -> Optional[spoken_stream_module.StreamedSpeech]:
        """The speaker of the turn's FIRST completion, sentence by sentence as it streams
        (``None`` for a later completion, a translated turn, or with the switch off)."""
        if turn is None or turn.result is not None or translation is not None:
            return None
        voice = self._voice
        if not self._config.spoken_stream or not callable(getattr(voice, "speak_whole", None)):
            return None
        serial = turn.serial
        return spoken_stream_module.StreamedSpeech(
            lambda text: self._voice_say(turn, text),
            lambda: self._is_superseded(serial),
            say_whole=lambda text: self._voice_say(turn, text, whole=True),
            queued_s=voice.queued_audio_s,
            failed=lambda reason: self._record(
                spoken_stream_module.APP_SPOKEN_STREAM_FAILED, reason, once=True
            ),
        )

    def _end_stream(self, turn: _VoiceTurn, speech: spoken_stream_module.StreamedSpeech) -> None:
        """The completion returned: wait for what the stream is saying, and keep it so the
        reply's own sentence loop says only what was not said (:meth:`_streamed_already`)."""
        turn.reply_text_at = self._clock()  # the text is complete now, before speech drains
        said = speech.finish(stall_s=self._stream_stall_s())
        # Added to, never replaced: a first completion that failed and was asked again has
        # already voiced what its stream said (review of PR 142, N1).
        turn.streamed_said += said
        turn.streamed_pending += said
        turn.streamed_dropped += speech.dropped
        turn.streamed_groups += speech.groups

    def _stream_stall_s(self) -> float:
        """How long the turn waits for the streamed speaker without progress: one synthesis
        call's own bound plus the decider's floor wait (both derived where they are set)."""
        bound = getattr(self._voice, "synthesis_bound_s", None)
        return (bound() if callable(bound) else 0.0) + barge_decider_module.FLOOR_WAIT_S

    def _turn_speech(self, voice: Any, turn: Optional[_VoiceTurn]) -> Any:
        """The voice's turn scope for a voice turn's own sentences (N3), else nothing."""
        scope = getattr(voice, "turn_speech", None)
        if turn is None or not callable(scope):
            return contextlib.nullcontext()
        return scope()

    def _voice_already_said(self, sentence: str) -> bool:
        """BackgroundRecall's ``already_said`` (review of PR 142, M1): whether the spoken
        stream already voiced *sentence* of this turn's reply, matched once. The reply's loop
        counts such sentences as spoken before it looks for a memory, so a memory that lands
        while the stream speaks is taken up after speech began, never before it."""
        turn = self._voice_turn_here()
        if turn is None or sentence.strip() not in turn.streamed_pending:
            return False
        turn.streamed_pending.remove(sentence.strip())
        return True

    def _streamed_already(self, turn: _VoiceTurn, sentence: str) -> bool:
        """True (and matched once) when the spoken stream already said *sentence*; a sentence
        said only after the stream is kept as a difference."""
        text = sentence.strip()
        if text in turn.streamed_pending:
            turn.streamed_pending.remove(text)
            return True
        if turn.streamed_said:
            turn.after_stream.append(text)
        return False

    def _spoken_after_stream(self, here: Any, spoken: str, english: bool) -> str:
        """*spoken* (the checked reply), with the claim check run on what the stream said that
        the reply does not hold (a preamble before a tool round): its correction, if any, is
        appended, so it is spoken after, as the reply's own correction is."""
        turn = self._voice_turn_here()
        if turn is None or not turn.streamed_said or here is None or turn.stream_checked:
            return spoken
        turn.stream_checked = True  # once per turn: a later completion does not repeat it
        checked = set(split_sentences(spoken))
        extra = " ".join(s for s in turn.streamed_said if s not in checked)
        if not extra:
            return spoken
        corrected = self._mesh_claim_check(here, extra, english)
        correction = corrected[len(extra) :].strip()
        return f"{spoken}\n\n{correction}" if correction and correction not in spoken else spoken

    def _spoken_sink(
        self,
        turn: Optional[_VoiceTurn],
        translation: Optional[Any],
        speech: Optional[spoken_stream_module.StreamedSpeech] = None,
    ) -> Optional[spoken_stream_module.SpokenStreamSink]:
        """The sink that prepares a spoken turn's sentences, or ``None`` (switch off, not the
        turn's own thread, a translated turn, or no voice that can prepare)."""
        voice = self._voice
        prepare = getattr(voice, "prepare", None)
        discard = getattr(voice, "prefetch_clear", None)
        if not self._config.spoken_stream or turn is None or translation is not None:
            return None
        if not callable(prepare) or not callable(discard):
            return None
        serial = turn.serial
        return spoken_stream_module.SpokenStreamSink(
            prepare,
            clean=self._spoken_clean,
            clock=self._clock,
            stopped=lambda: self._is_superseded(serial),
            discard=discard,
            record=lambda code, reason: self._record(code, reason, once=True),
            head=turn.result is None,
            speak=self._ready_offer(turn, speech) if speech is not None else None,
        )

    def _spoken_clean(self, sentence: str) -> str:
        """*sentence* without secrets or forged action lines, before it goes to synthesis
        (nothing counted: the reply's own checks count it once, on the whole text)."""
        return mesh_tools.strip_action_records(self._redacted(sentence))[0]

    def _spoken_turn_begin(self) -> None:
        """Arm the voice to cut the turn's first sentence short (spoken stream on only), and
        start the turn's fillers (either filler switch on only)."""
        self._fillers_begin()
        arm = getattr(self._voice, "arm_head_cut", None)
        if self._config.spoken_stream and callable(arm):
            arm(True)

    def _spoken_turn_end(self) -> None:
        """End the turn's fillers; disarm the voice and drop what the turn prepared and never
        said."""
        self._fillers_end()
        voice = self._voice
        if not self._config.spoken_stream or voice is None:
            return
        for name, args in (("arm_head_cut", (False,)), ("prefetch_clear", ())):
            method = getattr(voice, name, None)
            if callable(method):
                method(*args)

    def _note_speech(self, turn: _VoiceTurn, said: list[Any], text: str = "") -> None:
        """Fold one :meth:`Voice.speak` result's synthesis figures, and the text when any of it
        was queued, into the turn."""
        for result in said:
            if self._config.spoken_stream and getattr(result, "sentences_queued", 0):
                turn.said.append(getattr(result, "queued_text", "") or text)
            turn.synth_pieces += int(getattr(result, "synth_pieces", 0) or 0)
            at = getattr(result, "first_synth_at", None)
            if turn.first_synth_at is None and at is not None:
                turn.first_synth_at = at
                turn.first_piece_chars = getattr(result, "first_piece_chars", None)
                turn.first_piece_synth_s = getattr(result, "first_piece_synth_s", None)
                turn.first_synth_started_at = getattr(result, "first_synth_started_at", None)

    def _spoken_timing(
        self, turn: _VoiceTurn, eos_at: Optional[float], superseded: bool
    ) -> dict[str, Any]:
        """The turn record's spoken-stream fields (numbers and flags); ``{}`` switch off."""
        if not self._config.spoken_stream:
            return {}
        synth_s = turn.first_piece_synth_s
        differs = self._spoken_differs(turn, superseded)
        fields = {
            "first_sentence_at": turn.first_sentence_at,
            "first_synth_started_at": turn.first_synth_started_at,
            "first_synth_at": turn.first_synth_at,
            "synth_pieces": turn.synth_pieces,
            "first_piece_chars": turn.first_piece_chars,
            "first_piece_synth_ms": None if synth_s is None else round(synth_s * 1000.0, 3),
            "eos_to_first_sentence_ms": _elapsed_ms(eos_at, turn.first_sentence_at),
            "sentence_to_synth_start_ms": _elapsed_ms(
                turn.first_sentence_at, turn.first_synth_started_at
            ),
            "eos_to_first_synth_ms": _elapsed_ms(eos_at, turn.first_synth_at),
            "streamed_sentences": len(turn.streamed_said),
            "streamed_groups": turn.streamed_groups,
            "streamed_dropped": turn.streamed_dropped,
            "spoken_differs": differs,
        }
        return {"spoken_stream": True, "stream_fields": tuple(fields.items())}

    def _spoken_differs(self, turn: _VoiceTurn, superseded: bool) -> bool:
        """Whether what was spoken differs from the checked reply (a preamble, a correction or
        a change said after the stream); counted once per turn. A barge-in is not a change."""
        differs = bool(turn.after_stream) or bool(turn.streamed_pending and not superseded)
        with self._spoken_lock:
            self._spoken_counts["streamed_turns"] += int(bool(turn.streamed_said))
            self._spoken_counts["differed"] += int(differs)
            self._spoken_counts["dropped_on_barge_in"] += turn.streamed_dropped
        return differs

    def _said_before_silence(self, turn: _VoiceTurn) -> str:
        """What the spoken stream voiced in a turn that then chose silence (``stay_silent``
        after a preamble, seen live on 2026-12-21: the turn wrote no row); ``""`` if nothing."""
        return " ".join(turn.streamed_said).strip()

    def _spoken_trace(self, turn: _VoiceTurn) -> dict[str, Any]:
        """The transcript row's ``said`` whenever the stream is on: what was queued to the
        voice (a cut head alone when a barge-in stopped the rest), beside the row's text, which
        is the checked, generated reply. A stream that died mid-step keeps the sentences it
        voiced here, before the fixed apology that follows them."""
        if not self._config.spoken_stream:
            return {}
        return {"said": " ".join(turn.said)}

    def _spoken_status(self) -> dict[str, Any]:
        """``status()["spoken_stream"]`` and ``status()["spoken_thinking"]``."""
        try:
            voice_status = getattr(self._voice, "prefetch_status", None)
            prefetch = voice_status() if callable(voice_status) else None
        except Exception:  # noqa: BLE001  # a voice that cannot say has no prefetch to show
            prefetch = None
        return {
            "spoken_stream": {
                **spoken_stream_module.stream_status(
                    self._config.spoken_stream, self._config.spoken_stream_valid, prefetch
                ),
                **self._spoken_counts_now(),
            },
            "spoken_thinking": spoken_stream_module.thinking_status(
                self._config.spoken_thinking_off, self._config.spoken_thinking_valid
            ),
            **self._fillers_status(),
        }

    def _spoken_counts_now(self) -> dict[str, int]:
        with self._spoken_lock:
            return dict(self._spoken_counts)
