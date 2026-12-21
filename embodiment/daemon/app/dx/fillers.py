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
  gate, the same lock a filler is played under, so the two never interleave.
"""

from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.daemon import spoken_fillers as fillers_module
from embodiment.daemon.app.codes import APP_BOOTSTRAP_DEGRADED, APP_TURN_FAILED, _describe
from embodiment.daemon.app.turns import _VoiceTurn
from embodiment.persona_prompt import tool_prompt_language
from embodiment.personas import builtin_persona
from embodiment.silence import STAY_SILENT_TOOL_NAME
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry, bind_tools

#: At most this many think-tool reasons are kept on one turn's row (audit only).
_REASONS_KEPT = 4


@dataclass
class _Chain:
    """One completion chain of a spoken turn: whether it thinks from its next step on."""

    turn: _VoiceTurn
    state: fillers_module.TurnFillers
    offer_think: bool
    think: bool = False


class _FillersMixin:
    """DaemonApp: spoken fillers and the think tool."""

    def _think_tool_effective(self) -> bool:
        """The think tool is offered only with spoken thinking off (it turns thinking ON)."""
        return self._config.spoken_think_tool and self._config.spoken_thinking_off

    # ── the turn ────────────────────────────────────────────────────────────

    def _fillers_begin(self) -> None:
        """A spoken turn begins: its filler state, the phrases' audio, and the watcher."""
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
        """The turn ends: the watcher stops, after any filler it is playing."""
        turn = self._voice_turn_here()
        state = turn.fillers if turn is not None else None
        if state is not None:
            with state.gate:
                state.done.set()

    def _fillers_warm(self, language: str) -> None:
        """Synthesize the language's phrases once per voice, on a thread of their own."""
        voice = self._voice
        keep = getattr(voice, "keep_phrase", None)
        if not callable(keep) or not self._fillers.claim_warm(language, id(voice)):
            return
        phrases = fillers_module.PHRASES[language]

        def warm() -> None:
            for kind in fillers_module.WARM_ORDER:
                for phrase in phrases[kind]:
                    keep(phrase)

        threading.Thread(target=warm, name="fillers-warm", daemon=True).start()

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
        """Say one *kind* filler now, or drop it (counted, with why). True when it was played."""
        now = self._clock()
        if self._is_superseded(turn.serial) or self._barge_floor_wait(turn):
            state.done.set()  # a barge-in ended what this turn says
            return self._filler_dropped(state, kind, now, fillers_module.DROP_SUPERSEDED)
        voice = self._voice
        speak = getattr(voice, "speak_filler", None)
        text = self._fillers.rotor.pick(state.language, kind)
        with state.gate:
            reason = state.allowed(kind, now)
            if reason is None and not (callable(speak) and speak(text)):
                reason = fillers_module.DROP_NOT_READY
            if reason is None:
                state.note_said(kind, text, now)
        if reason is not None:
            return self._filler_dropped(state, kind, now, reason)
        self._fillers.rotor.said(text)
        self._fillers.count_said(kind)
        self._barge_note_spoken(text, turn)  # "what Gwen is saying" includes it
        if self._is_superseded(turn.serial):
            self._safely(voice.on_speech_started, APP_TURN_FAILED, "barge-in")
        return True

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

    # ── the completion chain: the tool round and the think tool ────────────

    def _fillers_chain(self, path: str, translation: Optional[Any]) -> Optional[_Chain]:
        """This completion's chain, on a spoken turn's own thread with either switch on."""
        turn = self._voice_turn_here() if path == "voice" else None
        state = turn.fillers if turn is not None else None
        if state is None:
            return None
        offer = self._think_tool_effective() and translation is None
        if offer and self._seam is None:
            self._record(
                APP_BOOTSTRAP_DEGRADED,
                "the seam is prebound; the think tool is not offered",
                once=True,
            )
            offer = False
        return _Chain(turn=turn, state=state, offer_think=offer)

    def _think_tools(
        self, chain: Optional[_Chain], bound: Callable[..., Any], tools: ToolRegistry
    ) -> tuple[Callable[..., Any], ToolRegistry]:
        """*bound* and *tools*, with the think tool added when the chain offers it."""
        if chain is None or not chain.offer_think:
            return bound, tools
        registry = ToolRegistry()
        for spec in tools.specs.values():
            registry.add(spec)
        registry.register(
            fillers_module.THINK_TOOL,
            fillers_module.THINK_TOOL_PARAMETERS,
            lambda **arguments: self._think_called(chain, arguments),
            description=fillers_module.THINK_TOOL_DESCRIPTION,
        )
        return bind_tools(self._seam, registry), registry

    def _think_called(self, chain: _Chain, arguments: dict[str, Any]) -> str:
        """The think tool ran: the rest of this chain thinks. The reason is kept, never used."""
        state = chain.state
        after_words = state.real_at is not None  # with the stream on, those words were spoken
        state.words_before_think += int(after_words)
        self._fillers.count_think(not state.thought, after_words)
        chain.think = state.thought = True
        reason = arguments.get("reason")
        if isinstance(reason, str) and reason.strip() and len(state.think_reasons) < _REASONS_KEPT:
            clean = self._redacted(reason.strip())
            state.think_reasons.append(clean[: fillers_module.MAX_REASON_CHARS])
        return fillers_module.THINK_TOOL_RESULT

    def _filler_complete(
        self, chain: Optional[_Chain], complete: Callable[..., Any]
    ) -> Callable[..., Any]:
        """*complete*, each step run thinking when the chain thinks, and a step that calls a
        tool followed by a filler (fillers on)."""
        if chain is None:
            return complete

        def step(messages: Any, *args: Any, **kwargs: Any) -> Any:
            with self._thinking_block(chain):
                reply = complete(messages, *args, **kwargs)
            self._after_step(chain, reply)
            return reply

        registry = getattr(complete, BOUND_REGISTRY_ATTR, None)
        if registry is not None:
            setattr(step, BOUND_REGISTRY_ATTR, registry)
        return step

    @staticmethod
    def _chain_thinks(chain: Optional[_Chain]) -> Callable[[], bool]:
        """Whether *chain*'s next step runs with thinking on (always False without a chain)."""
        return lambda: chain is not None and chain.think

    def _thinking_block(self, chain: _Chain) -> Any:
        """A step after the think tool: no ``chat_template_kwargs`` (thinking on), the same
        role and streaming, bounded at least by the text completion deadline (the spoken bound
        was measured without thinking)."""
        if not chain.think:
            return contextlib.nullcontext()
        holder = self._role_holder
        role, deadline = holder.current()
        bound = max(deadline, self._config.completion_deadline)
        return holder.using(role, bound, stream=holder.streams(), template_kwargs=None)

    def _after_step(self, chain: _Chain, reply: Any) -> None:
        """A step that asked for a tool (not ``stay_silent``) starts a tool round: a filler.
        The think tool asked for after her own words were spoken gets a rethink filler once
        those words are said."""
        names = [getattr(c, "name", "") for c in getattr(reply, "tool_calls", None) or ()]
        names = [n for n in names if n != STAY_SILENT_TOOL_NAME]
        if not names:
            return
        state = chain.state
        think = fillers_module.THINK_TOOL in names
        if think:
            state.think_at = self._clock()
        if not self._config.spoken_fillers:
            return
        if think and state.real_at is not None:
            threading.Thread(
                target=self._rethink_filler, args=(chain.turn, state), name="fillers", daemon=True
            ).start()
            return
        kind = fillers_module.KIND_THINK if think else fillers_module.KIND_TOOL
        self._filler_say(chain.turn, state, kind)

    def _rethink_filler(self, turn: _VoiceTurn, state: fillers_module.TurnFillers) -> None:
        """After the words already offered are said (bounded), the rethink filler; dropped when
        a sentence of the thought answer is ready first. Never raises."""
        try:
            speech = state.speech
            if speech is not None:
                speech.wait_idle(fillers_module.RETHINK_WAIT_S)
            self._filler_say(turn, state, fillers_module.KIND_RETHINK)
        except Exception as exc:  # noqa: BLE001  # a filler may fail; the turn may not
            self._record(APP_TURN_FAILED, f"fillers: {_describe(exc)}", once=True)

    # ── the record and status ───────────────────────────────────────────────

    def _fillers_trace(self, turn: _VoiceTurn) -> dict[str, Any]:
        """The transcript row's ``fillers`` (and ``thought``), with either switch on."""
        state = turn.fillers
        return state.trace() if state is not None else {}

    def _fillers_status(self) -> dict[str, Any]:
        """``status()["spoken_fillers"]`` and ``status()["spoken_think_tool"]``."""
        counts = self._fillers.snapshot()
        config = self._config
        return {
            "spoken_fillers": fillers_module.fillers_status(
                config.spoken_fillers, config.spoken_fillers_valid, counts
            ),
            "spoken_think_tool": fillers_module.think_tool_status(
                config.spoken_think_tool,
                config.spoken_think_tool_valid,
                config.spoken_thinking_off,
                counts,
            ),
        }
