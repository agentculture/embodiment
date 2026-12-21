"""The request handler's control, settings, persona, model and to-do routes."""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import unquote

from embodiment.http.server.codes import (
    _PERSONA_STATUS,
    BAD_REQUEST_CODE,
    CONVERSATION_BUSY_CODE,
    GET_ONLY_TEXT,
    LIBRARY_BAD_SHAPE_CODE,
    MALFORMED_MESSAGE,
    NEW_CONVERSATION_ROUTE,
    PERSONAS_NOT_CONFIGURED_CODE,
    PERSONAS_ROUTE,
    TODOS_ROUTE,
)
from embodiment.http.server.request import _parse_muted, _settings_of
from embodiment.http.server.util import _TODO_REFUSALS, _parse_object, _safe_token


class _HandlerControl:
    """The request handler's control, settings, persona, model and to-do routes."""

    def _control(self, route: str) -> None:
        app = self._app
        controls = app.controls
        if route == "/api/mic/mute":
            body = self._read_body()
            if body is None:
                return
            muted = _parse_muted(body)
            if muted is None:
                self._send_error(
                    400, BAD_REQUEST_CODE, 'the body must be {"muted": true} or {"muted": false}'
                )
                return
            self._invoke(route, controls.set_mute, muted)
            return
        if route == NEW_CONVERSATION_ROUTE:
            self._new_conversation()
            return
        callable_ = controls.start_voice if route.endswith("start") else controls.stop_voice
        self._invoke(route, callable_)

    def _new_conversation(self) -> None:
        """A busy refusal is a 409, not a 200: the page must not reset on it.

        An optional body ``{"persona"?, "model"?, "language"?}`` (t14) sets the NEW
        conversation: validated first (a refusal changes nothing, nothing ends), applied
        once the old one has ended."""
        body = self._read_body()
        if body is None:
            return
        settings: dict[str, str] = {}
        if body.strip():
            payload = _parse_object(body)
            if payload is None:
                self._send_error(400, BAD_REQUEST_CODE, "the body must be a JSON object")
                return
            settings = _settings_of(payload)
            if settings is None:
                self._send_error(400, BAD_REQUEST_CODE, "persona, model and language are strings")
                return
        if settings and not self._settings(None, settings, apply=False):
            return
        outcome = self._app.call_control(
            "api.conversation.new", self._app.controls.new_conversation
        )
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        result = outcome.result or {}
        if result.get("started") is False:
            self._send_error(409, CONVERSATION_BUSY_CODE, "a turn is in flight; try again")
            return
        if settings and not self._settings(None, settings, apply=True):
            return
        self._send_json(200, {"ok": True, "result": result})

    def _settings(
        self, conversation: Optional[str], settings: dict[str, str], *, apply: bool
    ) -> bool:
        """Validate or apply one request's persona/model/language. ``False`` once a
        refusal (a 400 with a stable code, nothing changed) is sent."""
        outcome = self._app.call_control(
            "api.conversation.settings",
            self._app.controls.conversation_settings,
            conversation,
            settings.get("persona"),
            settings.get("model"),
            settings.get("language"),
            apply,
        )
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return False
        code = (outcome.result or {}).get("code")
        if code:
            code = _safe_token(code) if isinstance(code, str) else "bad_setting"
            self._send_error(_PERSONA_STATUS.get(code, 400), code, "that setting was refused")
            return False
        return True

    def _personas_route(self, route: str, method: str) -> None:
        """``/api/personas`` (GET list, POST create) and ``/api/personas/{id}`` (PUT, DELETE)."""
        app = self._app
        controls = app.controls
        config = app.config
        timeout_s = config.control_timeout_s
        if route == PERSONAS_ROUTE:
            if method == "GET":
                self._read_route(
                    "api.personas",
                    controls.personas,
                    (),
                    timeout_s,
                    "personas",
                    PERSONAS_NOT_CONFIGURED_CODE,
                )
                return
            if method == "POST":
                self._persona_write("api.personas.create", controls.persona_create, ())
                return
            self._refuse_unread(405, "http-method-not-allowed", "personas is GET or POST")
            return
        try:
            persona_id = unquote(route[len(PERSONAS_ROUTE) + 1 :], errors="strict")
        except UnicodeDecodeError:
            persona_id = ""
        if method not in ("PUT", "DELETE"):
            self._refuse_unread(405, "http-method-not-allowed", "a persona is PUT or DELETE")
            return
        if not persona_id or "/" in persona_id or len(persona_id) > 64:
            self._refuse_unread(400, BAD_REQUEST_CODE, "not a persona id")
            return
        if method == "PUT":
            self._persona_write("api.personas.update", controls.persona_update, (persona_id,))
        else:
            self._persona_write(
                "api.personas.delete", controls.persona_delete, (persona_id,), body=False
            )

    def _persona_write(
        self, label: str, action: Any, args: tuple[Any, ...], *, body: bool = True
    ) -> None:
        app = self._app
        raw = self._read_body(limit=app.config.text_body_max_bytes)
        if raw is None:
            return
        if body:
            payload = _parse_object(raw)
            if payload is None:
                self._send_error(400, BAD_REQUEST_CODE, "the body must be a JSON object")
                return
            args = (*args, payload)
        outcome = app.call_control(label, action, *args)
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        result = outcome.result
        code = result.get("code") if isinstance(result, dict) else None
        if isinstance(code, str) and code:
            code = _safe_token(code)
            self._send_error(
                _PERSONA_STATUS.get(code, 400), code, "that persona change was refused"
            )
            return
        if not isinstance(result, dict):
            app._degrade(LIBRARY_BAD_SHAPE_CODE, f"{_safe_token(label)} answered a bad shape")
            self._send_error(502, LIBRARY_BAD_SHAPE_CODE, MALFORMED_MESSAGE)
            return
        self._send_json(200, result)

    def _models_route(self, method: str) -> None:
        if method != "GET":
            self._refuse_unread(405, "http-method-not-allowed", "models is GET only")
            return
        self._read_route(
            "api.models",
            self._app.controls.models,
            (),
            self._app.config.control_timeout_s,
            "roles",
            PERSONAS_NOT_CONFIGURED_CODE,
        )

    def _todo_set_route(self, route: str, method: str) -> None:
        """``POST /api/todos/{id}`` ``{"done": bool}``: mark one to-do (d16)."""
        if method != "POST":
            self._refuse_unread(405, "http-method-not-allowed", "marking a to-do is POST only")
            return
        try:
            todo_id = unquote(route[len(TODOS_ROUTE) + 1 :], errors="strict")
        except UnicodeDecodeError:
            todo_id = ""
        body = self._read_body()
        if body is None:
            return
        payload = _parse_object(body)
        done = payload.get("done") if payload is not None else None
        if not todo_id or "/" in todo_id or not isinstance(done, bool):
            self._send_error(400, BAD_REQUEST_CODE, 'the body must be {"done": true|false}')
            return
        outcome = self._app.call_control(
            "api.todos.set", self._app.controls.todo_set, todo_id, done
        )
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        result = outcome.result or {}
        refused = _TODO_REFUSALS.get(result.get("code") or "")
        if refused is not None or result.get("todo") is None:
            status, code, message = refused or _TODO_REFUSALS["todo-unknown"]
            self._send_error(status, code, message)
            return
        self._send_json(200, {"ok": True, "result": result})

    def _context_points_route(self, method: str) -> None:
        """``GET /api/context/points``: the strip's points (D5 t20), behind the guard."""
        if method != "GET":
            self._refuse_unread(405, "http-method-not-allowed", GET_ONLY_TEXT)
            return
        self._read_route(
            "api.context.points",
            self._app.controls.context_points,
            (),
            self._app.config.todos_timeout_s,
            "points",
        )
