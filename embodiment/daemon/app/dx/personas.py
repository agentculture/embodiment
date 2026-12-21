"""embodiment.daemon.app.dx.personas — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

Personas. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional

from embodiment.daemon.app.codes import (
    APP_PERSONA_MISSING,
    APP_PERSONAS_DEGRADED,
    CONVERSATION_PERSONAS_KEPT,
    PERSONA_MISSING_TEXT,
)
from embodiment.persona_prompt import compose_base
from embodiment.personas import BUILTIN_ID, LANGUAGES, Persona, PersonaStore
from embodiment.session import Session
from embodiment.turn import SYSTEM_PROMPT, TurnResult


class _PersonasMixin:
    """DaemonApp: personas."""

    # ── personas (t11): the conversation's persona, snapshotted per turn ────

    @property
    def personas(self) -> PersonaStore:
        """The operator's persona store (``<state>/personas.json``, 0600)."""
        return self._personas

    def conversation_persona_id(self, conversation: Optional[str] = None) -> str:
        """The persona id *conversation* speaks as (``None``: the live one).

        The built-in's id for a conversation nobody chose one for. An earlier
        conversation is reopened (d5), which reads its persona back from its
        transcript. The id is returned even when that persona was since deleted:
        :meth:`conversation_persona` says whether it still exists.
        """
        if conversation is None:
            with self._lock:
                session = self._session
        else:
            session = self._session_for(conversation)
        if session is None:
            return BUILTIN_ID
        return self._session_persona_id(session)

    def conversation_persona(self, conversation: Optional[str] = None) -> Optional[Persona]:
        """The persona *conversation* speaks as, or ``None`` when it is missing."""
        persona = self._personas.get(self.conversation_persona_id(conversation))
        self._fold_personas()
        return persona

    def set_conversation_persona(
        self, persona_id: str, conversation: Optional[str] = None
    ) -> Optional[Persona]:
        """Make *conversation* (``None``: the live one) speak as *persona_id*.

        Returns the persona, or ``None`` when there is no such persona or no such
        conversation (nothing changes then). A turn already running keeps the
        persona it started with; the next turn takes this one.
        """
        persona = self._personas.get(persona_id) if isinstance(persona_id, str) else None
        self._fold_personas()
        if persona is None:
            return None
        if conversation is None:
            session = self._ensure_session()
        else:
            session = self._session_for(conversation)
        if session is None:
            return None
        key = self._persona_key(conversation, session)
        with self._lock:
            self._keep_persona(key, persona.id)
        if isinstance(session, Session):
            session.persona_id = persona.id
        self._maybe_probe(self._session_role(session))  # its default role, if chosen so
        return persona

    def conversation_language(self, conversation: Optional[str] = None) -> Optional[str]:
        """The language override chosen for *conversation* (``None``: the live one), or
        ``None`` when it speaks its persona's own language."""
        if conversation is None:
            with self._lock:
                session = self._session
        else:
            session = self._session_for(conversation)
        return self._session_language(session)

    def set_conversation_language(
        self, language: Any, conversation: Optional[str] = None
    ) -> Optional[str]:
        """Make *conversation* speak *language* (``he``, ``en`` or ``none``) in place of
        its persona's, for this conversation only. Returns the language, or ``None``
        (nothing changes) for a language that is not one of those or no such
        conversation. A running turn keeps its language; the next one takes this."""
        if language not in LANGUAGES:
            return None
        session = (
            self._ensure_session() if conversation is None else self._session_for(conversation)
        )
        if session is None:
            return None
        key = self._persona_key(conversation, session)
        with self._lock:
            self._conversation_languages[key] = language
            self._conversation_languages.move_to_end(key)
            while len(self._conversation_languages) > CONVERSATION_PERSONAS_KEPT:
                self._conversation_languages.popitem(last=False)
        return language

    def _session_language(self, session: Any) -> Optional[str]:
        key = self._persona_key(None, session) if session is not None else None
        with self._lock:
            return self._conversation_languages.get(key) if key is not None else None

    def _session_for(self, conversation: str) -> Optional[Any]:
        """The live session when *conversation* is its id, else the reopened one."""
        live = self._current_session_log()
        if live is not None and live.stem == conversation:
            with self._lock:
                return self._session
        return self._resumed_session(conversation)

    def _persona_key(self, conversation: Optional[str], session: Any = None) -> Optional[str]:
        """The map key: the conversation's id, or the live session's (``""`` for a
        session without one); ``None`` while no live session exists."""
        if conversation:
            return conversation
        if session is None:
            with self._lock:
                session = self._session
        if session is None:
            return None
        sid = getattr(session, "session_id", None)
        return sid if isinstance(sid, str) else ""

    def _keep_persona(self, key: str, persona_id: str) -> None:
        """Record *key*'s persona, bounded. Caller holds ``self._lock``."""
        self._conversation_personas[key] = persona_id
        self._conversation_personas.move_to_end(key)
        while len(self._conversation_personas) > CONVERSATION_PERSONAS_KEPT:
            self._conversation_personas.popitem(last=False)

    def _session_persona_id(self, session: Any) -> str:
        """*session*'s persona id: the one chosen for it, else the one it carries
        (read back from its log on continue), else the built-in's."""
        if session is None:
            return BUILTIN_ID
        key = self._persona_key(None, session)
        with self._lock:
            chosen = self._conversation_personas.get(key) if key is not None else None
        if chosen is not None:
            return chosen
        carried = getattr(session, "persona_id", None) if isinstance(session, Session) else None
        return carried if isinstance(carried, str) and carried else BUILTIN_ID

    def _session_persona(self, session: Any) -> tuple[str, Optional[Persona]]:
        """The persona snapshot for a turn in *session*: (id, persona or ``None``)."""
        persona_id = self._session_persona_id(session)
        persona = self._personas.get(persona_id)
        self._fold_personas()
        if isinstance(session, Session) and session.persona_id is None:
            session.persona_id = persona_id
        language = self._session_language(session)
        if persona is not None and language is not None and language != persona.language:
            persona = replace(persona, language=language)
        return persona_id, persona

    def _typed_persona_id(self) -> Optional[str]:
        """The running typed turn's persona snapshot, for its assistant record."""
        turn = getattr(self._tls, "text_turn", None)
        return turn.persona_id if turn is not None else None

    def _persona_base(self, persona: Persona, path: str) -> str:
        """The base prompt: :func:`compose_base`, unless the built-in runs under a
        configured base prompt other than the shipped one, which stands as given."""
        if persona.builtin and self._config.system_prompt != SYSTEM_PROMPT:
            return self._config.system_prompt
        return compose_base(persona, path)

    def _persona_missing_result(self) -> TurnResult:
        """The turn's answer when its persona is gone: recorded, fixed, no model call."""
        self._record(
            APP_PERSONA_MISSING, "the conversation's persona is missing; the turn answered nothing"
        )
        return TurnResult(spoken=PERSONA_MISSING_TEXT, exit_reason=APP_PERSONA_MISSING)

    def _refuse_missing_persona(self) -> Optional[dict[str, Any]]:
        """A typed turn's refusal, before it writes anything, when its persona is gone."""
        session = getattr(self._tls, "conversation_session", None)
        if session is None:
            with self._lock:
                session = self._session
        _, persona = self._session_persona(session)
        if persona is not None:
            return None
        self._record(
            APP_PERSONA_MISSING, "the conversation's persona is missing; the turn was refused"
        )
        return {
            "ok": False,
            "reply": PERSONA_MISSING_TEXT,
            "sources": [],
            "turn_serial": None,
            "code": APP_PERSONA_MISSING,
            "http_status": 409,
        }

    def _fold_personas(self) -> None:
        """Record every persona-store degradation not yet recorded (its fixed token)."""
        reasons = list(self._personas.degradations)
        with self._lock:
            start, self._personas_folded = self._personas_folded, len(reasons)
        for reason in reasons[start:]:
            self._record(APP_PERSONAS_DEGRADED, reason)
