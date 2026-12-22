"""embodiment.daemon.app.dx.fillers — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

Spoken fillers and the think tool as one spoken turn sees them
(:mod:`embodiment.daemon.spoken_fillers` says what each does and what it does not). Off, every
method here leaves the turn as it was: no state on the turn, no watcher, the completion and its
tool list untouched, nothing new on the transcript row.

Where each trigger hooks in:

* the tool round: the turn's completion is wrapped (:meth:`_filler_complete`); a step that
  returns tool calls says a filler on the turn's thread before the tools run;
* the slow start and "still on it": one watcher thread per spoken turn
  (:meth:`_fillers_watch`), started when the turn begins and ended when it ends;
* the answer: every sentence of the model's own words marks the turn when it is ready (offered
  to the spoken stream, or handed to the voice) and is handed to the voice under the turn's
  gate, the same lock a filler is played under, so the two never interleave. A filler takes the
  gate without waiting (held: dropped), and never waits for the barge-in decider's floor.

A filler may fail; the turn may not: every entry point here that a turn calls is guarded.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any, Callable, Optional

from embodiment.daemon import spoken_fillers as fillers_module
from embodiment.daemon.app.codes import APP_TURN_FAILED, _describe
from embodiment.daemon.app.dx.think_tool import _Chain
from embodiment.daemon.app.turns import _VoiceTurn
from embodiment.persona_prompt import tool_prompt_language
from embodiment.personas import builtin_persona
from embodiment.silence import STAY_SILENT_TOOL_NAME


class _FillersMixin:
    """DaemonApp: spoken fillers (the think tool's chain: :mod:`.think_tool`)."""

    def _fillers_begin(self) -> None:
        """A spoken turn begins. Never raises: a failure leaves the turn as with both switches
        off (no filler state on it), recorded once."""
        try:
            self._fillers_start()
        except Exception as exc:  # noqa: BLE001  # a filler may fail; the turn may not
            turn = self._voice_turn_here()
            if turn is not None:
                turn.fillers = None
            self._record(APP_TURN_FAILED, f"fillers: {_describe(exc)}", once=True)

    def _fillers_start(self) -> None:
        """The turn's filler state, the phrases' audio, and the watcher."""
        if not (self._config.spoken_fillers or self._think_tool_effective()):
            return
        turn = self._voice_turn_here()
        if turn is None:
            return
        heard = getattr(self._tls, "heard", None)
        eos = getattr(heard, "eos_at", None)
        language = tool_prompt_language(turn.persona or builtin_persona())
        state = fillers_module.TurnFillers(eos if eos is not None else self._clock(), language)
        turn.fillers = state
        if self._config.spoken_fillers and self._voice is not None:
            self._fillers_warm(state.language)
            threading.Thread(
                target=self._fillers_watch, args=(turn, state), name="fillers", daemon=True
            ).start()

    def _fillers_end(self) -> None:
        """The turn ends. *done* is set first, without the gate: :meth:`TurnFillers.allowed` is
        read under the gate, so no filler passes it from here on. One that passed before holds
        the gate while its kept audio is handed over; that is waited for (so it is handed over
        before the turn ends), at most :data:`END_WAIT_S`, so a speaker stalled holding the
        gate cannot hold the turn's end."""
        turn = self._voice_turn_here()
        state = turn.fillers if turn is not None else None
        if state is None:
            return
        state.done.set()
        if state.gate.acquire(timeout=fillers_module.END_WAIT_S):
            state.gate.release()

    def _fillers_attached(self) -> None:
        """An ear attached: warm the built-in persona's phrases ahead of the first turn."""
        if self._config.spoken_fillers:
            self._fillers_warm(fillers_module.language_of(tool_prompt_language(builtin_persona())))

    def _fillers_warm(self, language: str) -> None:
        """Synthesize the language's phrases once per voice, on a thread of their own, at low
        priority (:meth:`_fillers_warm_phrases`); a failed warm-up may be claimed again later."""
        voice = self._voice
        keep = getattr(voice, "keep_phrase", None)
        counts = self._fillers
        if not callable(keep) or not counts.claim_warm(language, id(voice), self._clock()):
            return

        def warm() -> None:
            held = False
            try:
                held = self._fillers_warm_phrases(voice, keep, language)
            except Exception as exc:  # noqa: BLE001  # a phrase not kept is a filler not said
                self._record(APP_TURN_FAILED, f"fillers warm: {_describe(exc)}", once=True)
            finally:
                counts.warm_done(language, id(voice), held, self._clock())

        threading.Thread(target=warm, name="fillers-warm", daemon=True).start()

    def _fillers_warm_phrases(self, voice: Any, keep: Callable[[str], Any], language: str) -> bool:
        """Keep each phrase, one at a time and never while a spoken turn is in flight, so a
        synthesis for a phrase never competes with an answer's (at most the one phrase under
        way when a turn starts). False at the first phrase not kept."""
        for kind in fillers_module.WARM_ORDER:
            for phrase in fillers_module.PHRASES[language][kind]:
                if not self._fillers_quiet(voice) or not keep(phrase):
                    return False
        return True

    def _fillers_quiet(self, voice: Any) -> bool:
        """Wait while a spoken turn is in flight; False when the daemon stops or the voice
        is no longer *voice*."""
        pause = threading.Event()
        while self._voice is voice and not (self._closed or self._stopping):
            with self._lock:
                busy = self._turns_in_flight > 0
            if not busy:
                return True
            pause.wait(fillers_module.WARM_PAUSE_S)
        return False

    def _fillers_watch(self, turn: _VoiceTurn, state: fillers_module.TurnFillers) -> None:
        """The slow-start and "still on it" fillers, until the turn ends. Never raises."""
        try:
            while not state.done.wait(fillers_module.TICK_S):
                kind = state.due(
                    self._clock(), idle=self._fillers_idle(), working=turn.result is None
                )
                if kind is not None:
                    self._filler_say(turn, state, kind)
        except Exception as exc:  # noqa: BLE001  # a filler may fail; the turn may not
            self._record(APP_TURN_FAILED, f"fillers: {_describe(exc)}", once=True)

    def _fillers_idle(self) -> bool:
        """Nothing is sounding or queued on the voice."""
        voice = self._voice
        if voice is None or self._barge_sounding(voice, self._ear_endpoint):
            return False
        queued = getattr(voice, "queued_audio_s", None)
        return not callable(queued) or queued() <= 0

    # ── saying one ──────────────────────────────────────────────────────────

    def _filler_say(self, turn: _VoiceTurn, state: fillers_module.TurnFillers, kind: str) -> bool:
        """Say one *kind* filler now, or drop it (counted, with why). True when it was played.
        It never waits: not for the floor, not for the turn's gate."""
        now = self._clock()
        if self._is_superseded(turn.serial):
            state.done.set()  # a barge-in ended what this turn says
            return self._filler_dropped(state, kind, now, fillers_module.DROP_SUPERSEDED)
        reason = self._filler_floor_held() or state.allowed(kind, now)
        text = ""
        if reason is None:
            text = self._fillers.rotor.pick(state.language, kind)
            reason = self._filler_under_gate(state, kind, text, now)
        if reason is not None:
            return self._filler_dropped(state, kind, now, reason)
        self._fillers.rotor.said(text)
        self._fillers.count_said(kind)
        self._barge_note_spoken(text, turn)  # "what Gwen is saying" includes it
        if self._is_superseded(turn.serial):
            self._safely(self._voice.on_speech_started, APP_TURN_FAILED, "barge-in")
        return True

    def _filler_floor_held(self) -> Optional[str]:
        """:data:`DROP_FLOOR_HELD` while a sustained segment holds the barge-in decider's
        floor (decider on only): a filler is dropped, never waits for it."""
        held = self._config.barge_decider and not self._barge_floor.is_set()
        return fillers_module.DROP_FLOOR_HELD if held else None

    def _filler_under_gate(
        self, state: fillers_module.TurnFillers, kind: str, text: str, now: float
    ) -> Optional[str]:
        """Play *text* under the turn's gate, taken without waiting: held, an answer sentence
        (or another filler) is being handed to the voice, and the filler is dropped. Checked
        again under the gate, so a sentence marked ready before it wins. None when played."""
        if not state.gate.acquire(blocking=False):
            return fillers_module.DROP_GATE_HELD
        try:
            reason = state.allowed(kind, now)
            speak = getattr(self._voice, "speak_filler", None)
            if reason is None and not (callable(speak) and speak(text)):
                reason = fillers_module.DROP_NOT_READY
            if reason is None:
                state.note_said(kind, text, now)
            return reason
        finally:
            state.gate.release()

    def _filler_dropped(
        self, state: fillers_module.TurnFillers, kind: str, now: float, reason: str
    ) -> bool:
        state.note_attempt(kind, now)
        self._fillers.count_dropped(reason)
        return False

    def _filler_gate(self, turn: Optional[_VoiceTurn]) -> Any:
        """Around one answer sentence handed to the voice: the turn is marked as speaking its
        own words, and the sentence waits for a filler being played (switches off: nothing)."""
        state = getattr(turn, "fillers", None)
        if state is None:
            return contextlib.nullcontext()
        state.real_at = self._clock()
        return state.gate

    def _filler_settle(self, turn: Optional[_VoiceTurn], queued: bool) -> None:
        """After :meth:`_filler_gate`: a sentence that was queued makes the turn voiced; while
        nothing of the turn's own words was ever queued or offered, one that was not (its
        synthesis failed, or a barge-in) leaves the turn as if it had not spoken."""
        state = getattr(turn, "fillers", None)
        if state is None:
            return
        if queued:
            state.voiced = True
        elif not state.voiced and state.offered_at is None:
            state.real_at = None

    def _ready_offer(self, turn: _VoiceTurn, speech: Any) -> Callable[[str], Any]:
        """*speech*'s offer (the spoken stream's speaker), marking the turn when a sentence is
        ready."""
        state = turn.fillers
        if state is None:
            return speech.offer
        state.speech = speech

        def ready(sentence: str) -> Any:
            state.real_at = state.offered_at = self._clock()
            return speech.offer(sentence)

        return ready

    def _after_step(self, chain: _Chain, reply: Any) -> None:
        """A step that asked for a tool (not ``stay_silent``) starts a tool round: a filler.
        The think tool asked for after her own words were spoken gets a rethink filler once
        those words are said."""
        names = [getattr(c, "name", "") for c in getattr(reply, "tool_calls", None) or ()]
        names = [n for n in names if n != STAY_SILENT_TOOL_NAME]
        if not names:
            return
        kind = self._step_filler_kind(chain.state, names)
        if kind is None or not self._config.spoken_fillers:
            return
        if kind == fillers_module.KIND_RETHINK:
            threading.Thread(
                target=self._rethink_filler,
                args=(chain.turn, chain.state),
                name="fillers",
                daemon=True,
            ).start()
            return
        self._filler_say(chain.turn, chain.state, kind)

    def _step_filler_kind(self, state: fillers_module.TurnFillers, names: list[str]) -> Any:
        """The filler a step's tool calls ask for. Only the turn's first think call says one
        (``think``, or ``rethink`` after her words were spoken); a later one alone says none."""
        if fillers_module.THINK_TOOL not in names:
            return fillers_module.KIND_TOOL
        first = state.think_at is None
        state.think_at = self._clock()
        if first:
            spoken = state.real_at is not None
            return fillers_module.KIND_RETHINK if spoken else fillers_module.KIND_THINK
        others = any(n != fillers_module.THINK_TOOL for n in names)
        return fillers_module.KIND_TOOL if others else None

    def _rethink_filler(self, turn: _VoiceTurn, state: fillers_module.TurnFillers) -> None:
        """After the words already offered are said (bounded), the rethink filler; dropped when
        a sentence of the thought answer is ready first, or when those words are still being
        said at the bound (never between two of them). Never raises."""
        try:
            speech = state.speech
            if speech is not None and not speech.wait_idle(fillers_module.RETHINK_WAIT_S):
                reason = fillers_module.DROP_STILL_SPEAKING
                self._filler_dropped(state, fillers_module.KIND_RETHINK, self._clock(), reason)
                return
            self._filler_say(turn, state, fillers_module.KIND_RETHINK)
        except Exception as exc:  # noqa: BLE001  # a filler may fail; the turn may not
            self._record(APP_TURN_FAILED, f"fillers: {_describe(exc)}", once=True)

    # ── the record and status ───────────────────────────────────────────────

    def _fillers_trace(self, turn: _VoiceTurn) -> dict[str, Any]:
        """The transcript row's ``fillers`` (and ``thought``), with either switch on."""
        state = turn.fillers
        return state.trace() if state is not None else {}

    def _fillers_before_silence(self, turn: _VoiceTurn) -> None:
        """Fillers were said on a turn that chose silence and writes no row: a ledger note,
        never a row (a row is in the window a later turn reads as Gwen's reply)."""
        state = turn.fillers
        if state is None or not state.said:
            return
        kinds = ", ".join(f["kind"] for f in state.said)
        self._record(
            fillers_module.APP_FILLERS_BEFORE_SILENCE,
            f"turn {turn.turn_ref}: {len(state.said)} filler(s) said ({kinds}), then silence",
        )
