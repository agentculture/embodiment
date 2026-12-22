"""embodiment.daemon.app.dx.seams — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The background-recall seams. Split out of :mod:`embodiment.daemon.app` to keep each file under
400 lines: the methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any, Optional

from embodiment.daemon import context_strip as context_strip_module
from embodiment.daemon.app.codes import APP_NO_ENDPOINT, APP_TURN_FAILED, _describe
from embodiment.daemon.app.models import APP_TEXT_MODEL_UNAVAILABLE
from embodiment.daemon.app.prompts import FALLBACK_TEXT_EN, _fallback_code
from embodiment.daemon.app.turn_helpers import (
    _answered,
    _compose_prompt,
    _continuation,
    _fell_back,
    _replay_after_tool_round,
    _reply_text,
    _stop_after_refusal,
)
from embodiment.daemon.app.turns import _RECALL_INDEX_SIZE, _ChatTarget, _RecallSeen, _VoiceTurn
from embodiment.daemon.recall_events import PURPOSE_FOLLOW_UP, CompletionRequest, Recalled
from embodiment.persona_prompt import tool_prompt_language
from embodiment.personas import Persona, builtin_persona
from embodiment.turn import FALLBACK_TEXT, TurnConfig, TurnResult
from embodiment.turn import turn as run_one_turn


class _SeamsMixin:
    """DaemonApp: the background-recall seams."""

    # ── the background-recall seams (t13's injected seams, bound here) ───

    def _complete_turn(
        self,
        query: str,
        window: list[dict[str, str]],
        memory: str,
        clock: str,
        continuation: str = "",
        collector: Optional[Any] = None,
        persona: Optional[Persona] = None,
        path: str = "voice",
        target: Optional[_ChatTarget] = None,
    ) -> tuple[TurnResult, bool]:
        """ONE completion through the turn path: (scrubbed result, whether a tool ran).

        Every completion — reply, remainder, restart, follow-up, typed — goes
        through :func:`embodiment.turn.turn` with the same tools, the same scrub
        and the same tool-round answer, so no path speaks a secret or leaves a
        tool round silent. *memory* is :func:`render_recalled` output, the ONE
        place recall enters a prompt; *continuation* is fixed text plus Gwen's
        own earlier sentences, never the user's words. *collector* — a typed turn's
        only (c39) — adds that turn's library tools to this completion.

        *persona* (t11; ``None`` is the built-in) and *path* (``"voice"`` or
        ``"typed"``) choose the base prompt and the tool prompts' language, and
        nothing else: the tools, the write guard and the turn's config are the same.

        *target* (t12) is the role this completion asks and its bound, set on the ONE
        :class:`RoleHolder` the seam reads (``None``: the configured speaker, as before).
        A refusal from that role (:class:`TextModelUnavailable`) is answered with fixed
        text naming it, recorded as :data:`APP_TEXT_MODEL_UNAVAILABLE`; the seam is not
        called again inside this completion.
        """
        persona = persona if persona is not None else builtin_persona()
        target = target or self._default_target()
        translation = self._turn_translation(persona, query)
        bound, tools = self._turn_tools(collector, translation, target)
        chain = self._fillers_chain(path, translation)  # spoken fillers / the think tool
        bound, tools = self._think_tools(chain, bound, tools)
        complete, refused = _stop_after_refusal(bound)
        if path == "voice" and target.role != self._config.role and target.gate is None:
            # A measured spoken role (the speaker is exempt; a gated one does not speak): every
            # live completion is a sample, so the p90 its deadline is derived from follows
            # the rig (review of #117, finding 9).
            complete = self._timed_spoken(complete, target, translation, self._chain_thinks(chain))
        complete = self._filler_complete(chain, complete)
        # Answers from the mesh enter beside recall, fenced and attributed (c14).
        here = self._turn_here()
        mesh_block = here.mesh_block if here is not None else ""
        # Arrivals (D5 t17) through the same fence, with their own label, beside them.
        arrivals = self._arrival_block(here)
        recalled = "\n\n".join(part for part in (memory, mesh_block, arrivals) if part)
        self._strip_extras = recalled  # what the strip's context adds to the window
        english = tool_prompt_language(persona) == "en"
        config = TurnConfig(
            role=target.role,
            fallback_text=FALLBACK_TEXT_EN if english else FALLBACK_TEXT,
            system_prompt=_compose_prompt(
                self._persona_base(persona, path),
                window,
                recalled,
                tool_prompt=self._turn_tool_prompt(collector, persona),
                clock=clock,
                continuation=continuation,
            ),
        )
        before = self._tool_counts()
        with self._completion_block(target, path, translation):
            result = run_one_turn(query, complete, tools=tools, config=config)
        if refused:
            result = self._unavailable_result(refused[0], result)
        if mesh_block and here is not None and _answered(result, bool(refused)):
            here.mesh_consumed = True  # the mesh answers it read were used
        if arrivals and here is not None:  # an operator turn's arrivals, read once (c43)
            self._arrival_turns.entered(
                here, _answered(result, bool(refused)) or result.silence is not None
            )
        # Before the session, the transcript, the bus or the voice see it.
        scrubbed = self._scrub_reply(result.spoken)
        silent = self._noted_silence(result, path)
        spoken = self._answer_tool_step(
            scrubbed, before, language="en" if english else "he", silent=silent
        )
        spoken = self._reply_checks(here, spoken, english, result.tool_calls)
        spoken = self._spoken_after_stream(here, spoken, english)
        # Operator, 2026-10-31: "I need to know when fallback occurs". The code of the
        # fixed text that stood in for the model's answer, shown with the reply.
        self._tls.turn_fallback = _fallback_code(
            refused=bool(refused),
            replaced=spoken != scrubbed,
            spoken=result.spoken,
            fallback_text=config.fallback_text,
            degradations=result.degradations,
        )
        if spoken != result.spoken:
            result = replace(result, spoken=spoken)
        for degradation in result.degradations:
            self._fold("turn", degradation)
        return result, self._tool_counts()[0] != before[0]

    def _voice_complete(self, request: CompletionRequest) -> str:
        """The ``complete`` seam of the voice turn's :class:`BackgroundRecall`."""
        turn = self._voice_turn_here()
        if turn is None or request.purpose == PURPOSE_FOLLOW_UP:
            return self._follow_up_text(request)
        first = turn.result is None
        gate = turn.target.gate if turn.target is not None else None
        if not first and (
            turn.tool_round or turn.persona is None or turn.unavailable or gate is not None
        ):
            return _replay_after_tool_round(turn.first_text, request)
        if turn.persona is None or gate is not None:
            return self._voice_refused_reply(turn)
        result, tooled = self._complete_turn(
            turn.query,
            turn.window,
            request.memory,
            turn.clock,
            _continuation(request),
            persona=turn.persona,
            target=turn.target,
        )
        self._voice_note_result(turn, result, tooled)
        if first:
            turn.result = result
            turn.first_text = result.spoken
            turn.reply_text_at = turn.reply_text_at or self._clock()  # streamed: set at its end
        elif _fell_back(result):
            # Unusable as a remainder: BackgroundRecall keeps the first
            # completion's unspoken sentences instead (recorded by it).
            return ""
        if request.memory:
            turn.rendered_ids = self._seen(request.memory).ids
        turn.final_text = " ".join((*request.spoken, result.spoken)).strip()
        return _reply_text(result)

    def _voice_refused_reply(self, turn: _VoiceTurn) -> str:
        """The voice turn's own line when no model may answer it (no persona, or gated)."""
        turn.result = (
            self._persona_missing_result()
            if turn.persona is None
            else self._voice_gated_result(turn.target)
        )
        turn.first_text = turn.final_text = turn.result.spoken
        turn.reply_text_at = self._clock()
        return turn.result.spoken

    def _voice_note_result(self, turn: _VoiceTurn, result: Any, tooled: bool) -> None:
        """Fold one completion's outcome into the voice turn's running state."""
        turn.unavailable = turn.unavailable or result.exit_reason == APP_TEXT_MODEL_UNAVAILABLE
        turn.fallback = turn.fallback or getattr(self._tls, "turn_fallback", None)
        turn.steps += result.steps
        turn.tool_round = turn.tool_round or tooled

    def _follow_up_text(self, request: CompletionRequest) -> str:
        """A late memory's one follow-up (off by default), composed off the turn thread.

        The window is the session as it is NOW, so the follow-up sees the reply
        it follows. An unusable completion is dropped by the unprompted seam —
        the never-silent rule does not apply to speech nobody asked for.
        """
        with self._lock:
            session = self._session
        _, persona = self._session_persona(session)
        if persona is None:
            return ""  # the persona is gone: nothing unprompted is said for it
        target = self._turn_target(session, spoken=True)
        if target.gate is not None:
            return ""  # the role may not speak yet: nothing unprompted is said on it
        result, _ = self._complete_turn(
            request.query,
            self._window_now(),
            request.memory,
            self._clock_line(),
            _continuation(request),
            persona=persona,
            target=target,
        )
        if _fell_back(result) or result.exit_reason == APP_TEXT_MODEL_UNAVAILABLE:
            return ""
        return result.spoken

    def _voice_speak(self, sentence: str) -> None:
        """The ``speak`` seam: ONE sentence to the voice, timed and barge-in checked.

        :meth:`Voice.speak` publishes each sentence as its own ``reply`` event,
        so the dashboard transcript shows a reply sentence by sentence.
        """
        turn = self._voice_turn_here()
        if turn is not None and self._streamed_already(turn, sentence):
            return  # the spoken stream said it already
        self._voice_say(turn, sentence)

    def _voice_say(self, turn: Optional[_VoiceTurn], sentence: str, whole: bool = False) -> bool:
        """Speak *sentence* for *turn* (from its own thread, or the spoken stream's); *whole*:
        a group of sentences in one synthesis request (:meth:`Voice.speak_whole`). True when
        some of it was queued to the voice (or, with no voice, published); False when nothing
        was: superseded while waiting on the floor, interrupted, or its synthesis failed."""
        if self._barge_floor_wait(turn):
            return False  # superseded while a sustained segment held the floor (barge-in decider)
        voice = self._voice
        if turn is not None:
            turn.handed = True
        if voice is None:
            if turn is None or not turn.no_voice_recorded:
                self._record(APP_NO_ENDPOINT, "nothing to speak through; the reply was not voiced")
            if turn is not None:
                turn.no_voice_recorded = True
            self._publish_reply(sentence, superseded=False)
            return True
        said: list[Any] = []
        self._barge_note_spoken(sentence, turn)  # what the barge-in decider is told (off: nothing)
        speak = voice.speak_whole if whole else voice.speak
        # Never interleaved with a filler (fillers off: nothing); a filler stays outside the
        # voice's turn scope.
        with self._filler_gate(turn), self._turn_speech(voice, turn):
            self._safely(lambda: said.append(speak(sentence)), APP_TURN_FAILED, "speak")
        queued = any(getattr(result, "sentences_queued", 1) for result in said)
        self._filler_settle(turn, queued)
        if turn is not None:
            turn.voiced = True
            at = next((getattr(r, "first_play_at", None) for r in said), None)
            if turn.first_play_at is None and at is not None:
                turn.first_play_at = at
            self._note_speech(turn, said, sentence)
            if self._is_superseded(turn.serial):
                # The hairline case: speech_started landed while this sentence
                # was being queued. Stop it through the voice's own barge-in.
                self._safely(voice.on_speech_started, APP_TURN_FAILED, "barge-in")
        self._fold_voice(voice)
        return queued

    def _voice_stop_playback(self) -> None:
        """The ``stop_playback`` seam: the SAME path barge-in uses (c61)."""
        voice = self._voice
        if voice is not None:
            self._safely(voice.on_speech_started, APP_TURN_FAILED, "restart")

    def _floor_held(self) -> bool:
        """The ``floor_held`` seam. Never raises.

        On the voice turn's own thread the floor is held exactly when the turn
        was superseded — a ``speech_started`` already did that, and a reply
        loop must never be stopped by a flag the ear may never clear. Off it
        (a follow-up), anyone speaking, any turn in flight or waiting, or a
        daemon that is stopping, holds the floor: a follow-up never talks over.
        """
        turn = self._voice_turn_here()
        if turn is not None:
            return self._is_superseded(turn.serial)
        with self._lock:
            return bool(
                self._floor_taken
                or self._stopping
                or self._turns_in_flight > 0
                or self._turn_queue.qsize() > 0
            )

    def _voice_turn_here(self) -> Optional[_VoiceTurn]:
        """The voice turn in flight, if THIS thread is the one running it."""
        turn = self._voice_turn
        if turn is not None and turn.thread == threading.get_ident():
            return turn
        return None

    def _background_recall(self, query: str) -> Recalled:
        """The ``recall`` seam: the counted, bounded recall, on the recall job."""
        seen = self._recall(query)
        if seen.rendered:
            with self._lock:
                self._recall_seen[seen.rendered] = seen
                self._recall_seen.move_to_end(seen.rendered)
                while len(self._recall_seen) > _RECALL_INDEX_SIZE:
                    self._recall_seen.popitem(last=False)
        return Recalled(
            rendered=seen.rendered,
            relevance=seen.relevance,
            count=len(seen.ids) if seen.rendered else 0,
        )

    def _seen(self, rendered: str) -> _RecallSeen:
        with self._lock:
            return self._recall_seen.get(rendered) or _RecallSeen(rendered=rendered)

    def _record_recall_event(self, code: str, reason: str) -> None:
        self._record(code, reason, source="recall-events")

    def _strip_source(self) -> list[str]:
        """The context the strip chunks: the window, then the last completion's extras."""
        return context_strip_module.context_segments(self._window_now(), self._strip_extras)

    def _window_now(self) -> list[dict[str, str]]:
        with self._lock:
            session = self._session
        if session is None:
            return []
        try:
            messages = session.messages()
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"window: {_describe(exc)}")
            return []
        return [m for m in messages if isinstance(m, dict)]

    def _settle_recalls(self, deadline: float) -> None:
        """Close both orchestrators and give their recall jobs a bounded wait."""
        for events in (self._recall_events, self._text_recall):
            events.close()
        share = max(0.0, float(deadline)) / 2
        for events in (self._recall_events, self._text_recall):
            events.wait(share)
