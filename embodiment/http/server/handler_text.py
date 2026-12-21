"""The request handler's text, clip, inlet and chat routes."""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.http.server.codes import (
    _CHAT_REQUEST_ID_RE,
    _CHAT_RESULT_STATES,
    BAD_REQUEST_CODE,
    CHAT_PENDING_STATE,
    CHAT_RESULTS_NOT_CONFIGURED_CODE,
    CHAT_ROUTE,
    CLIP_ROUTE,
    CONVERSATION_HEADER,
    INLET_BAD_EVENT_CODE,
    LIBRARY_BAD_SHAPE_CODE,
    MALFORMED_MESSAGE,
    SPEAK_TRUNCATED_HEADER,
    TEXT_REFUSED_CODE,
    UNKNOWN_ROUTE_TEXT,
)
from embodiment.http.server.request import (
    _SETTINGS_HEADERS,
    _clip_extras,
    _inlet_event,
    _safe_header_value,
    _settings_of,
)
from embodiment.http.server.types import ControlOutcome
from embodiment.http.server.util import _parse_object, _safe_token, _turn_marks


class _HandlerText:
    """The request handler's text, clip, inlet and chat routes."""

    def _text_route(self, route: str) -> None:
        if route == CLIP_ROUTE:
            self._clip_route()
            return
        app = self._app
        config = app.config
        body = self._read_body(limit=config.text_body_max_bytes)
        if body is None:
            return
        key = "message" if route == CHAT_ROUTE else "text"
        payload = _parse_object(body)
        if payload is None:
            self._send_error(400, BAD_REQUEST_CODE, f'the body must be {{"{key}": ...}}')
            return
        value = payload.get(key)
        if route == CHAT_ROUTE:
            self._chat_route(payload, value)
            return
        outcome = app.call_text(
            "api.speak", app.controls.speak, value, timeout_s=config.speak_timeout_s
        )
        self._answer_speak(outcome)

    def _clip_route(self) -> None:
        app = self._app
        config = app.config
        body = self._read_body(
            limit=config.clip_max_bytes,
            require_length=True,
            read_deadline_s=config.clip_read_deadline_s,
        )
        if body is None:
            return
        settings = _settings_of({k: self.headers.get(h) for k, h in _SETTINGS_HEADERS})
        if settings is None:
            self._send_error(400, BAD_REQUEST_CODE, "persona, model and language are text")
            return
        conversation = self.headers.get(CONVERSATION_HEADER) or None
        if settings and not self._settings(conversation, settings, apply=True):
            return
        args = (body, *_clip_extras(self.headers))
        outcome = app.call_text(
            "api.clip", app.controls.clip, *args, timeout_s=config.clip_timeout_s
        )
        self._answer_text(outcome, ("transcript", "reply"), serial=True, sources=True)

    def _inlet_route(self, method: str) -> None:
        """``POST /api/inlet/event``: one relayed event, handed to the injected control.

        The guard already admitted it on the inlet's own credential. Here: the body is
        bounded and length-declared before it is read, the event is validated down to
        the known fields (anything else in the body is dropped, never passed on), and
        the control decides what became of it. Unbound is a 503 on
        :data:`CONTROL_UNBOUND_CODE`.
        """
        if method != "POST":
            self._refuse_unread(405, "http-method-not-allowed", "the inlet is POST only")
            return
        body = self._read_body(limit=self._app.config.inlet_body_max_bytes, require_length=True)
        if body is None:
            return
        payload = _parse_object(body)
        event = _inlet_event(payload) if payload is not None else None
        if event is None:
            self._send_error(
                400,
                INLET_BAD_EVENT_CODE if payload is not None else BAD_REQUEST_CODE,
                "the body must be an event: id, source, type and text",
            )
            return
        outcome = self._app.call_control("api.inlet.event", self._app.controls.event_inlet, event)
        if self._text_refusal(outcome) or self._layer_refusal(outcome.result):
            return
        verdict = outcome.result.get("outcome")
        self._send_json(
            200,
            {
                "ok": True,
                "code": "",
                "id": event["id"],
                "outcome": _safe_token(verdict) if isinstance(verdict, str) else "accepted",
            },
        )

    def _chat_result_route(self, request_id: str, method: str) -> None:
        """``GET /api/chat/{request_id}``: a typed answer that outlived its request."""
        if method != "GET":
            self._refuse_unread(405, "http-method-not-allowed", "a chat result is GET only")
            return
        if not _CHAT_REQUEST_ID_RE.match(request_id):
            self._refuse_unread(404, "http-unknown-route", UNKNOWN_ROUTE_TEXT)
            return
        app = self._app
        action = app.controls.chat_result
        if action is None:
            app._degrade(CHAT_RESULTS_NOT_CONFIGURED_CODE, "api.chat.result is not configured")
            self._send_error(503, CHAT_RESULTS_NOT_CONFIGURED_CODE, "not configured here")
            return
        outcome = app.call_text(
            "api.chat.result", action, request_id, timeout_s=app.config.control_timeout_s
        )
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        result = outcome.result
        if not isinstance(result, dict) or result.get("state") not in _CHAT_RESULT_STATES:
            app._degrade(LIBRARY_BAD_SHAPE_CODE, "api.chat.result answered a bad shape")
            self._send_error(502, LIBRARY_BAD_SHAPE_CODE, MALFORMED_MESSAGE)
            return
        self._send_json(200, result)

    def _chat_route(self, payload: dict[str, Any], value: Any) -> None:
        app = self._app
        # An optional "conversation" continues an earlier conversation (d5); without
        # one the turn joins the live session, as before.
        conversation = payload.get("conversation")
        settings = _settings_of(payload)
        if settings is None:
            self._send_error(400, BAD_REQUEST_CODE, "persona, model and language are strings")
            return
        continued = conversation if isinstance(conversation, str) and conversation else None
        request_id = payload.get("request_id")
        if request_id is not None and not (
            isinstance(request_id, str) and _CHAT_REQUEST_ID_RE.match(request_id)
        ):
            self._send_error(400, BAD_REQUEST_CODE, "request_id is a short token")
            return
        if settings and not self._settings(continued, settings, apply=True):
            return
        if request_id is not None:
            args: tuple[Any, ...] = (value, continued, request_id)
        else:
            args = (value, continued) if continued is not None else (value,)
        outcome = app.call_text(
            "api.chat",
            app.controls.chat,
            *args,
            timeout_s=app.config.chat_timeout_s,
            # A 202 promises the answer can be fetched by its id: only with a result store.
            hand_off=request_id is not None and app.controls.chat_result is not None,
        )
        if outcome.status == 202:
            self._send_json(
                202, {"ok": True, "state": CHAT_PENDING_STATE, "request_id": request_id}
            )
            return
        self._answer_text(outcome, ("reply",), serial=True, sources=True, silent=True)

    def _text_refusal(self, outcome: ControlOutcome) -> bool:
        """Answer a transport-level failure (unbound, slow, raised). ``True`` if answered."""
        if outcome.ok:
            return False
        self._send_error(outcome.status, outcome.code, outcome.message)
        return True

    def _layer_refusal(self, result: dict[str, Any]) -> bool:
        """Answer ``ok`` not true from the text layer with its own code and status."""
        if result.get("ok") is True:
            return False
        code = result.get("code")
        code = _safe_token(code) if isinstance(code, str) and code else TEXT_REFUSED_CODE
        status = result.get("http_status")
        if not isinstance(status, int) or isinstance(status, bool) or not 400 <= status <= 599:
            status = 502
        self._app._degrade(TEXT_REFUSED_CODE, f"a text route answered {status} ({code})")
        self._send_error(status, code, "the request was refused")
        return True

    def _answer_text(
        self,
        outcome: ControlOutcome,
        fields: tuple[str, ...],
        *,
        serial: bool = False,
        sources: bool = False,
        silent: bool = False,
    ) -> None:
        """A text route's 200. ``serial`` adds ``turn_serial`` (int or null; chat and
        clip both run a typed turn) and ``turn_ref`` (the turn's reference, or null),
        ``sources`` the chat's cited records, ``silent`` the chat's ``"silent": true``,
        present only when the turn chose silence."""
        if self._text_refusal(outcome) or self._layer_refusal(outcome.result):
            return
        result = outcome.result
        reply: dict[str, Any] = {"ok": True, "code": ""}
        for name in fields:
            value = result.get(name, "")
            reply[name] = value if isinstance(value, str) else ""
        if sources:
            cited = result.get("sources")
            reply["sources"] = cited if isinstance(cited, list) else []
        if serial:
            reply.update(_turn_marks(result))
        if silent and result.get("silent") is True:
            reply["silent"] = True
        self._send_json(200, reply)

    def _answer_speak(self, outcome: ControlOutcome) -> None:
        if self._text_refusal(outcome) or self._layer_refusal(outcome.result):
            return
        audio = outcome.result.get("audio")
        if not isinstance(audio, (bytes, bytearray)) or not audio:
            self._app._degrade(TEXT_REFUSED_CODE, "a speak route had no audio to send")
            self._send_error(502, "speak-no-audio", "no audio was produced")
            return
        kind = outcome.result.get("content_type")
        kind = kind if isinstance(kind, str) and kind.startswith("audio/") else "audio/wav"
        # A cut answer says so (code review of #110): read-aloud must not report it heard.
        extra = {SPEAK_TRUNCATED_HEADER: "1"} if outcome.result.get("truncated") is True else None
        self._send(200, bytes(audio), _safe_header_value(kind), extra=extra)

    def _invoke(self, route: str, action: Optional[Callable[..., Any]], *args: Any) -> None:
        label = route.replace("/", ".").strip(".")
        outcome = self._app.call_control(label, action, *args)
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        self._send_json(200, {"ok": True, "result": outcome.result})
