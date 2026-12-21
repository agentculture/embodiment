"""embodiment.daemon.app_dx_chat — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The chat routes and continuing an earlier conversation. Split out of
:mod:`embodiment.daemon.app` to keep each file under 400 lines: the methods moved here
unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment.daemon.app_codes import APP_CONVERSATION_NOT_FOUND, APP_TEXT_FOLLOW_UP_UNROUTED
from embodiment.daemon.app_facade import facade
from embodiment.daemon.app_models import (
    APP_CHAT_TURN_FAILED,
    APP_TEXT_MODEL_UNAVAILABLE,
    CHAT_RESULT_FIELDS,
    CHAT_ROLE_FIELD,
    RESUMED_CONVERSATIONS,
    _late_result,
    _valid_request_id,
)
from embodiment.daemon.app_sources import _typed_sources, chat_source
from embodiment.daemon.app_turn_helpers import _logged_field, _logged_persona
from embodiment.daemon.app_turns import _TextTurn
from embodiment.daemon.history import VIA_TYPED, clip_via
from embodiment.daemon.recall_events import CompletionRequest
from embodiment.personas import BUILTIN_ID
from embodiment.session import STARTED_BY_FIELD as SESSION_STARTED_BY_FIELD
from embodiment.session import Session


class _ChatMixin:
    """DaemonApp: the chat routes and continuing an earlier conversation."""

    def _typed_turn_for(self, request: CompletionRequest) -> Optional[_TextTurn]:
        """The newest finished typed turn this late recall belongs to."""
        with self._lock:
            recent = list(self._text_turns_recent)
        for turn in reversed(recent):
            if turn.replying or turn.query != request.query:
                continue
            if tuple(request.spoken) in ((), (turn.final_text or turn.first_text,)):
                return turn
        return None

    def _text_speak(self, text: str) -> None:
        """The ``speak`` seam of a typed turn: the page, never the room's speaker."""
        if self._text_turn_here() is not None:
            return  # the reply itself: the route returns it; nothing is played
        turn = getattr(self._tls, "follow_up_turn", None)
        self._tls.follow_up_turn = None
        if turn is None:
            self._record(APP_TEXT_FOLLOW_UP_UNROUTED, "a follow-up had no turn", source="text")
            return
        with self._lock:
            self._text_follow_ups += 1
        # A later chat message on the same stream (c64): the serial ties it to
        # the typed turn it follows. Scrubbed like every reply; sources as the
        # page renders them — textContent only, marked untrusted there.
        self._publish(
            "reply",
            {
                "text": self._scrub_reply(text),
                "turn_serial": turn.serial,
                "sources": [chat_source(record) for record in turn.follow_up_records],
                "follow_up": True,
            },
        )

    def _control_chat(
        self, message: Any, conversation: Optional[str] = None, request_id: Any = None
    ) -> dict[str, Any]:
        """``Controls.chat``: one typed turn, its reply, its sources and its serial.

        With *conversation*, the turn continues that earlier conversation (d5): its
        turns are the window and the new ones go to its log, as if it never stopped.
        With a well-formed *request_id* the result is also kept, pending then done, for
        :meth:`_control_chat_result`: it outlives the route's own clock and the page.
        """
        rid = request_id if _valid_request_id(request_id) else None
        if rid is not None:
            self._keep_chat_result(rid, None)
        self._tls.chat_request_id = rid
        try:
            result = self._chat_outcome(message, conversation)
        except BaseException:
            if rid is not None:  # never left pending: the page would wait forever
                failed = dict.fromkeys(CHAT_RESULT_FIELDS)
                self._keep_chat_result(
                    rid, {**failed, "ok": False, "code": APP_CHAT_TURN_FAILED, "sources": []}
                )
            raise
        finally:
            self._tls.chat_request_id = None
        if rid is not None:
            self._keep_chat_result(rid, _late_result(result))
        return result

    def _keep_chat_result(self, rid: str, result: Optional[dict[str, Any]]) -> None:
        with self._lock:
            self._chat_results.pop(rid, None)
            self._chat_results[rid] = result
            while len(self._chat_results) > facade().MAX_CHAT_RESULTS:
                self._chat_results.popitem(last=False)

    def _control_chat_result(self, request_id: Any) -> dict[str, Any]:
        """``GET /api/chat/{request_id}``: ``pending``, ``done`` with the result, or
        ``unknown`` (never sent, malformed, dropped by the bound, or before a restart)."""
        if not _valid_request_id(request_id):
            return {"state": "unknown", "result": None}
        with self._lock:
            if request_id not in self._chat_results:
                return {"state": "unknown", "result": None}
            result = self._chat_results[request_id]
        if result is None:
            return {"state": "pending", "result": None}
        return {"state": "done", "result": dict(result)}

    def _chat_outcome(self, message: Any, conversation: Optional[str]) -> dict[str, Any]:
        self._tls.text_turn = None
        refused = self._enter_conversation(conversation)
        if refused is None:
            refused = self._refuse_missing_persona()
        if refused is not None:
            self._tls.conversation_session = None
            return refused
        self._tls.run_via = VIA_TYPED  # the operator's own typed words (run control)
        try:
            result = self._text_turns.handle_text(message)
        finally:
            self._tls.conversation_session = None
            self._tls.run_via = None
        turn = getattr(self._tls, "text_turn", None)
        if turn is not None and turn.unavailable and result.ok:
            # The chosen role refused (t12): its own code, never the gateway-down one.
            return {
                "ok": False,
                "reply": result.reply,
                "sources": [],
                "turn_serial": turn.serial,
                "turn_ref": turn.turn_ref,
                "code": APP_TEXT_MODEL_UNAVAILABLE,
                "http_status": 503,
            }
        sources = self._anchored(_typed_sources(turn)) if (turn and result.ok) else []
        if turn is not None:
            turn.shown_sources = tuple(sources)
        return {
            "ok": result.ok,
            "reply": result.reply,
            "sources": sources,
            "turn_serial": turn.serial if turn is not None else None,
            "turn_ref": turn.turn_ref if turn is not None else None,
            "code": result.code,
            "http_status": result.http_status,
            "fallback": turn.fallback if turn is not None else None,
            # A chosen silence (issue 90): the page marks it; the reason stays in the event.
            "silent": result.silent,
        }

    def _control_speak(self, text: Any) -> dict[str, Any]:
        """``Controls.speak``: synthesise for the requesting browser; nothing is played."""
        result = self._text_turns.speak_message(text)
        return {
            "ok": result.ok,
            "audio": result.audio,
            "truncated": bool(result.truncated),
            "content_type": result.content_type,
            "code": result.code,
            "http_status": result.http_status,
        }

    def _control_clip(
        self,
        audio: Any,
        declared_duration_s: Optional[float],
        conversation: Optional[str] = None,
        origin: Optional[str] = None,
        client_at: Optional[float] = None,
    ) -> dict[str, Any]:
        """``Controls.clip``: transcribe in memory, then answer as a typed turn (in the
        earlier *conversation* it continues, when one is named). *origin* is the page's
        word for the clip — ``recorded`` on its mic or ``uploaded`` as a file (d7) — and
        *client_at* the page's own claim of when it was recorded, or the file's date (d12)."""
        self._tls.text_turn = None
        refused = self._enter_conversation(conversation)
        if refused is not None:
            return {**refused, "transcript": ""}
        self._tls.run_via = clip_via(origin)  # an uploaded file is not his own words
        try:
            result = self._text_turns.handle_clip(
                audio,
                declared_duration_s=declared_duration_s,
                via=clip_via(origin),
                client_at=client_at,
            )
        finally:
            self._tls.conversation_session = None
            self._tls.run_via = None
        turn = getattr(self._tls, "text_turn", None)
        if turn is not None and turn.unavailable and result.ok:
            return {
                "ok": False,
                "transcript": result.transcript,
                "reply": result.reply,
                "sources": [],
                "turn_serial": result.turn_serial,
                "code": APP_TEXT_MODEL_UNAVAILABLE,
                "http_status": 503,
            }
        return {
            "ok": result.ok,
            "transcript": result.transcript,
            "reply": result.reply,
            # Carried for the page; the clip route forwards only transcript and reply today.
            "sources": self._anchored(_typed_sources(turn)) if (turn and result.ok) else [],
            "turn_serial": result.turn_serial if result.ok else None,
            "turn_ref": turn.turn_ref if (turn is not None and result.ok) else None,
            "code": result.code,
            "http_status": result.http_status,
        }

    # ── continuing an earlier conversation (deviation d5) ───────────────────

    def _enter_conversation(self, conversation: Optional[str]) -> Optional[dict[str, Any]]:
        """Route this thread's turn into *conversation*; a refusal dict if it can't be.

        ``None`` or the live session's own id is the live session. Anything else must
        be a conversation the history lists, reopened as a :class:`Session` on its own
        log with its turns restored — the operator's "like we never stopped".
        """
        self._tls.conversation_session = None
        if not conversation:
            return None
        live = self._current_session_log()
        if live is not None and live.stem == conversation:
            return None
        session = self._resumed_session(conversation)
        if session is None:
            self._record(APP_CONVERSATION_NOT_FOUND, "no such earlier conversation")
            return {
                "ok": False,
                "reply": "",
                "sources": [],
                "turn_serial": None,
                "code": APP_CONVERSATION_NOT_FOUND,
                "http_status": 404,
            }
        self._tls.conversation_session = session
        return None

    def _resumed_session(self, conversation: str) -> Optional[Any]:
        """The reopened session for *conversation*, cached; None if it isn't listed."""
        with self._lock:
            cached = self._resumed.get(conversation)
            if cached is not None:
                self._resumed.move_to_end(conversation)
                return cached
        agent = self._mesh_session(conversation)
        if agent is not None:
            return agent  # an agent conversation still open: the same session, one writer
        found = self._history().conversation(conversation)
        if not found:
            return None
        session = Session(
            self._state, self._memory, session_id=conversation, added_by=self._config.added_by
        )
        stamps_ = [t["ts"] for t in found["turns"] if isinstance(t.get("ts"), (int, float))]
        session.restore(
            (
                (t["role"], t["text"], t.get("actions") or [], t.get(SESSION_STARTED_BY_FIELD))
                for t in found["turns"]
            ),
            last_turn_at=max(stamps_) if stamps_ else None,
        )
        log_path = getattr(session.transcript, "path", None)
        logged = _logged_persona(log_path)
        logged_role = _logged_field(log_path, CHAT_ROLE_FIELD)
        with self._lock:
            if logged_role is not None and conversation not in self._conversation_roles:
                self._keep_role(conversation, logged_role)
            if conversation not in self._conversation_personas:
                self._keep_persona(conversation, logged or BUILTIN_ID)
            session.persona_id = self._conversation_personas[conversation]
            self._resumed[conversation] = session
            while len(self._resumed) > RESUMED_CONVERSATIONS:
                self._resumed.popitem(last=False)
        return session
