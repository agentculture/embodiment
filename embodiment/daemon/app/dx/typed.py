"""embodiment.daemon.app.dx.typed — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

Typed turns. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from embodiment import silence as silence_module
from embodiment.daemon.app.codes import APP_TEXT_FOLLOW_UP_UNROUTED
from embodiment.daemon.app.models import APP_TEXT_MODEL_UNAVAILABLE
from embodiment.daemon.app.roles import _LiveText
from embodiment.daemon.app.sources import _LockedSession, _TypedReply
from embodiment.daemon.app.turn_helpers import (
    _continuation,
    _fell_back,
    _replay_after_tool_round,
    _reply_text,
)
from embodiment.daemon.app.turns import _previous_page_sources, _TextTurn
from embodiment.daemon.history import TURN_REF_FIELD
from embodiment.daemon.recall_events import PURPOSE_FOLLOW_UP, CompletionRequest
from embodiment.library import tools as library_tools


class _TypedMixin:
    """DaemonApp: typed turns."""

    # ── typed turns (t14 handlers, t10 routes) ───────────────────────────

    def _locked_session(self) -> Any:
        """The session :class:`TextTurns` writes to, behind the conversation lock: the
        earlier conversation this turn continues (d5), else the live session."""
        session = getattr(self._tls, "conversation_session", None) or self._ensure_session()
        if session is None:
            return None
        return _LockedSession(
            session,
            self._conversation,
            self._conversation_bound(),
            self._typed_persona_id,
            trace=self._typed_trace,
            user_extra=self._mesh_user_extra,
        )

    def _conversation_bound(self) -> float:
        """How long a typed turn waits for the conversation: one completion deadline."""
        return max(0.05, self._config.completion_deadline)

    def _hold_conversation(self) -> bool:
        """``hold_conversation`` for :class:`TextTurns`: the conversation, BOUNDED.

        Taken before the typed turn writes its user turn and held until its
        assistant turn is written, so a typed turn neither races a voice turn's
        session writes nor blocks a worker past the bound. ``False`` is busy:
        :class:`TextTurns` records :data:`APP_TEXT_TURN_BUSY` (the same code) and
        answers a retryable 503 having written nothing.
        """
        if self._conversation.acquire(timeout=self._conversation_bound()):
            with self._lock:
                self._typed_in_flight += 1
            self._arrival_turns.operator_turn()  # a daemon-started turn in flight gives way
            return True
        with self._lock:
            self._text_busy += 1
        return False

    def _release_conversation(self) -> None:
        with self._lock:
            self._typed_in_flight = max(0, self._typed_in_flight - 1)
        self._conversation.release()

    def _run_text_turn(self, message: str) -> "_TypedReply":
        """``run_text_turn`` for :class:`TextTurns`: recall + senses, NO speaker.

        It never adds to the session — :class:`TextTurns` does ``add_user``
        before and ``add_assistant`` after, so a typed turn joins the same
        session and transcript log as a spoken one (c58). It runs inside the
        conversation :meth:`_hold_conversation` took; the reply carries the
        typed turn's serial so a clip can answer with it.
        """
        with self._presence_busy():
            reply = self._run_text_turn_locked(message)
        turn = getattr(self._tls, "text_turn", None)
        if turn is None:
            return _TypedReply(spoken=reply)
        return _TypedReply(spoken=reply, turn_serial=turn.serial, turn_ref=turn.turn_ref)

    def _run_text_turn_locked(self, message: str) -> str:
        with self._lock:
            self._text_serial += 1
            self._text_turns_run += 1
            serial = self._text_serial
            resumed = getattr(self._tls, "conversation_session", None)
            session = resumed or self._session
            conversation = getattr(resumed, "session_id", None)
            previous = _previous_page_sources(self._text_turns_recent, conversation)
        persona_id, persona = self._session_persona(session)
        turn = _TextTurn(
            serial=serial,
            thread=threading.get_ident(),
            query=message,
            window=self._window(session),
            clock=self._clock_line(),
            collector=(
                library_tools.CitationCollector()
                if self._library is not None
                or self._conversations is not None
                or self._todos_available()
                else None
            ),
            previous_sources=previous,
            conversation=conversation,
            persona_id=persona_id,
            persona=persona,
            target=self._turn_target(session, spoken=False, query=self._operator_words(message)),
            run_via=str(getattr(self._tls, "run_via", None) or ""),
        )
        inbound = getattr(self._tls, "mesh_inbound", None)
        self._mesh_begin(
            turn, conversation or str(getattr(session, "session_id", "") or ""), inbound
        )
        self._arm_library_guard(turn)
        self._tls.text_turn = turn
        with self._lock:
            self._text_turns_recent.append(turn)
        # An agent's turn (t15) is labelled on the page with its conversation and nick.
        labels = {"conversation": conversation, "mesh": inbound.nick} if inbound is not None else {}
        self._publish("transcript", {"role": "user", "text": message, "typed": True, **labels})
        request_id = getattr(self._tls, "chat_request_id", None)
        live = (
            _LiveText(
                self._publish,
                self._redacted,
                request_id,
                lambda code, reason: self._record(code, reason, source="text", once=True),
            )
            if request_id
            else None
        )
        try:
            if live is not None:
                with self._role_holder.streaming(live):
                    outcome = self._text_recall.run_turn(message)
            else:
                outcome = self._text_recall.run_turn(message)
        finally:
            if live is not None:
                live.flush()
            turn.replying = False
            self._mesh_end(turn)
        return self._typed_reply(turn, outcome, labels)

    def _typed_reply(self, turn: _TextTurn, outcome: Any, labels: dict[str, Any]) -> str:
        """A finished typed turn's reply, published to the page; a chosen silence (issue
        90) is neither published nor kept: :class:`TextTurns` writes nothing as Gwen's."""
        if getattr(outcome, "silent", False):
            return silence_module.SilentReply()
        reply = turn.final_text or turn.first_text or " ".join(outcome.spoken)
        if turn.collector is not None and turn.collector.library_text_in_context and reply:
            with self._lock:
                self._library_replies.append(reply)
        # No turn_serial on this event: the page already has the answer from the
        # response, and Chat.tsx appends every serial'd reply as a NEW message.
        if turn.fallback:
            labels = {**labels, "fallback": turn.fallback}
        request_id = getattr(self._tls, "chat_request_id", None)
        if request_id:
            labels = {**labels, "request_id": request_id}
        labels = {**labels, TURN_REF_FIELD: turn.turn_ref}
        self._publish("reply", {"text": reply, "typed": True, **labels})
        self._run_claims_after(turn, reply)  # queued only: decided off this thread
        return reply

    def _text_turn_here(self) -> Optional[_TextTurn]:
        turn = getattr(self._tls, "text_turn", None)
        if turn is not None and turn.replying and turn.thread == threading.get_ident():
            return turn
        return None

    def _text_complete(self, request: CompletionRequest) -> str:
        """The ``complete`` seam of the typed turn's :class:`BackgroundRecall`."""
        if request.purpose == PURPOSE_FOLLOW_UP:
            return self._text_follow_up(request)
        turn = self._text_turn_here()
        if turn is None:
            return ""
        first = turn.result is None
        if not first and (turn.tool_round or turn.persona is None or turn.unavailable):
            return _replay_after_tool_round(turn.first_text, request)
        if turn.persona is None:
            turn.result = self._persona_missing_result()
            turn.first_text = turn.final_text = turn.result.spoken
            return turn.result.spoken
        result, tooled = self._complete_turn(
            turn.prompt_query or turn.query,
            turn.window,
            request.memory,
            turn.clock,
            _continuation(request),
            collector=turn.collector,
            persona=turn.persona,
            path="typed",
            target=turn.target,
        )
        turn.unavailable = turn.unavailable or result.exit_reason == APP_TEXT_MODEL_UNAVAILABLE
        turn.fallback = turn.fallback or getattr(self._tls, "turn_fallback", None)
        turn.tool_round = turn.tool_round or tooled
        if first:
            turn.result = result
            turn.first_text = result.spoken
        elif _fell_back(result):
            return ""
        if request.memory:
            turn.records = self._seen(request.memory).records
        turn.final_text = result.spoken
        return _reply_text(result)

    def _text_follow_up(self, request: CompletionRequest) -> str:
        """Compose a typed turn's late memory follow-up; route it to that turn's serial."""
        turn = self._typed_turn_for(request)
        if turn is None:
            self._record(APP_TEXT_FOLLOW_UP_UNROUTED, "no recent typed turn matched", source="text")
            return ""
        self._tls.follow_up_turn = None
        if turn.persona is None or turn.unavailable:
            return ""  # the persona is gone, or its role refused: nothing unprompted
        result, _ = self._complete_turn(
            request.query,
            turn.window,
            request.memory,
            self._clock_line(),
            _continuation(request),
            persona=turn.persona,
            path="typed",
            target=turn.target,
        )
        if _fell_back(result) or result.exit_reason == APP_TEXT_MODEL_UNAVAILABLE:
            return ""
        turn.follow_up_records = self._seen(request.memory).records
        self._tls.follow_up_turn = turn
        return result.spoken
