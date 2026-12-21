"""embodiment.daemon.app.dx.routes — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The HTTP routes' callables. Split out of :mod:`embodiment.daemon.app` to keep each file under
400 lines: the methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment import voice_latency as voice_latency_module
from embodiment.daemon.app.codes import APP_CONVERSATION_NOT_FOUND
from embodiment.personas import BUILTIN_ID, LANGUAGES, PersonaError


class _RoutesMixin:
    """DaemonApp: the HTTP routes' callables."""

    # ── the HTTP routes' callables (t14): personas, models, a conversation's settings ──

    def _control_personas(self) -> dict[str, Any]:
        personas = [p.to_dict() for p in self._personas.list()]
        self._fold_personas()
        return {"personas": personas, "builtin_id": BUILTIN_ID}

    def _persona_call(self, call: Callable[[], Any]) -> dict[str, Any]:
        try:
            result = call()
        except PersonaError as exc:
            self._fold_personas()
            return {"code": exc.code}
        self._fold_personas()
        return result

    def _control_persona_create(self, fields: dict[str, Any]) -> dict[str, Any]:
        fields = dict(fields)
        if "persona_id" in fields:  # the store's own parameter name is not a field
            return {"code": "unknown_field"}
        pid = fields.pop("id", None)
        return self._persona_call(
            lambda: {"persona": self._personas.create(persona_id=pid, **fields).to_dict()}
        )

    def _control_persona_update(self, persona_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        if "persona_id" in fields:
            return {"code": "unknown_field"}
        return self._persona_call(
            lambda: {"persona": self._personas.update(persona_id, **fields).to_dict()}
        )

    def _control_persona_delete(self, persona_id: str) -> dict[str, Any]:
        def delete() -> dict[str, Any]:
            if self._personas.delete(persona_id):
                return {"deleted": persona_id}
            return {"code": "not_found"}

        return self._persona_call(delete)

    def _control_models(self) -> dict[str, Any]:
        """``GET /api/models``: the roles the gateway reported, with each one's voice-latency
        state; never a key (the snapshot carries none)."""
        models = self._models_status()
        return {
            "roles": [
                {
                    "role": r["role"],
                    "model": r["model"],
                    "ready": r["ready"],
                    "host": r["host"],
                    "voice": r["voice"],
                    "voice_p90_s": r["voice_p90_s"],
                }
                for r in models["roles"]
            ],
            "stale": models["stale"],
            "age_s": models["age_s"],
            "conversation_role": self.conversation_role(),
            "conversation": self._live_choices(),
        }

    def _live_choices(self) -> dict[str, Any]:
        """The live conversation's persona, and the model and language CHOSEN for it
        (``None`` where none was: the persona's own applies), so a reloaded page shows
        what the next turn will use rather than the defaults."""
        with self._lock:
            session = self._session
        key = self._persona_key(None, session) if session is not None else None
        with self._lock:
            persona = self._conversation_personas.get(key) if key is not None else None
        return {
            # CHOSEN values only (review #2 of #122): a default reported here would come
            # back as an explicit choice on every chat
            "persona": persona,
            "model": self._chosen_role(session),
            "language": self._session_language(session),
        }

    def _control_conversation_settings(
        self,
        conversation: Optional[str],
        persona: Optional[str],
        model: Optional[str],
        language: Optional[str],
        apply: bool,
    ) -> dict[str, Any]:
        """Validate (``apply`` false) or apply the optional persona, model and language of
        one request. Validation changes nothing; a refusal is ``{"code": ...}``."""
        refused = self._settings_refusal(conversation, persona, model, language)
        if refused is None and apply:
            refused = self._apply_settings(conversation or None, persona, model, language)
        return {"code": refused}

    def _settings_refusal(
        self,
        conversation: Optional[str],
        persona: Optional[str],
        model: Optional[str],
        language: Optional[str],
    ) -> Optional[str]:
        """The refusal code for one request's settings, or ``None``; changes nothing."""
        if persona is not None and self._personas.get(persona) is None:
            self._fold_personas()
            return "unknown_persona"
        if model is not None and (
            voice_latency_module.combo_key(model) != model
            or (model != self._config.role and self._listed(model) is None)
        ):
            return "unknown_model"
        if language is not None and language not in LANGUAGES:
            return "bad_language"
        if conversation and self._session_for(conversation) is None:
            return APP_CONVERSATION_NOT_FOUND
        return None

    def _apply_settings(
        self,
        target: Optional[str],
        persona: Optional[str],
        model: Optional[str],
        language: Optional[str],
    ) -> Optional[str]:
        """Apply the validated settings to *target*; the refusal code, or ``None``."""
        if persona is not None and self.set_conversation_persona(persona, target) is None:
            return "unknown_persona"
        if model is not None and self.set_conversation_role(model, target) is None:
            return "unknown_model"
        if language is not None and self.set_conversation_language(language, target) is None:
            return "bad_language"
        return None
