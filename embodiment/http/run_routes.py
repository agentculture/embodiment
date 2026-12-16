"""The run routes and the arrivals read (D5 t16; c17, h8, o4, o15).

A mixin of the dashboard's request handler (:class:`embodiment.http.server._Handler`): the
page reaches a run only through the daemon, because a browser cannot open the core's Unix
socket. Every route here is under ``/api/``, so the guard (the install secret, or
Cloudflare Access on the public host) has already answered 401 before any of this runs; the
inlet's own credential opens none of them.

======================================  ======  ==========================================
route                                   method  answers
======================================  ======  ==========================================
``/api/runs``                           GET     ``{"ok", "core", "runs": [...]}``
``/api/runs/{id}``                      GET     ``{"ok", "core", "run": {...}}``
``/api/runs/{id}/events``               GET     ``{"ok", "core", "run_id", "events": [{"cursor",
                                                "at", "kind", "text", "state"}], "truncated"}``
``/api/runs/{id}/steer``                POST    ``{"message", "idempotency_key"?}``
``/api/runs/{id}/stop``                 POST    ``{}``
``/api/runs/{id}/answer``               POST    ``{"question_id", "answer"?, "choice_ids"?,
                                                "decision"?, "idempotency_key"?}``
``/api/arrivals?after=&since=&unseen=`` GET     ``{"ok", "arrivals": [...], "unseen",
                                                "after_found"}``
``/api/arrivals/seen``                  POST    ``{"ids": [...]}`` -> ``{"ok", "changed",
                                                "unseen"}``
======================================  ======  ==========================================

A refusal is ``{"ok": false, "code", "error": {"code", "message"}}`` with the control's
declared code (``run-refused-*``) and its HTTP status; the core's own refusal adds
``core_code``. A response is built from the run book's view and a whitelist of the core's
fields: it never holds a token. The text of a question or an arrival is the run's own: it is
returned as data, and nothing here puts it into a prompt.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlsplit

RUNS_ROUTE = "/api/runs"
ARRIVALS_ROUTE = "/api/arrivals"
ARRIVALS_SEEN_ROUTE = ARRIVALS_ROUTE + "/seen"

#: The run controls are not bound (the runs lane is off): every run route says so.
RUNS_NOT_CONFIGURED_CODE = "runs-not-configured"
#: A control answered something that is not the shape the route needs.
RUNS_BAD_SHAPE_CODE = "runs-bad-shape"
#: The request's own faults.
RUNS_BAD_REQUEST_CODE = "http-bad-request"
UNKNOWN_RUN_ROUTE_CODE = "http-unknown-route"
NO_SUCH_ROUTE = "no such API route"

#: A run id, an arrival id and an idempotency key: a token of plain characters.
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,160}\Z")
_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}\Z")
#: How many arrival ids one mark may name (the page's own list is far smaller).
MAX_SEEN_IDS = 200
#: The run body's bound, sized from what it may carry (review N9): the longest steer message
#: or answer text (the controls' ``MAX_MESSAGE_CHARS`` and ``MAX_ANSWER_CHARS``), the most
#: choice ids at their longest, each character at its longest as escaped JSON (``\uXXXX``,
#: six bytes), and the envelope (the keys, a key, a question id).
MAX_TEXT_CHARS = 4000
MAX_CHOICE_ID_TOTAL_CHARS = 50 * 200
MAX_JSON_BYTES_PER_CHAR = 6
ENVELOPE_BYTES = 2048
RUN_BODY_MAX_BYTES = (
    MAX_TEXT_CHARS + MAX_CHOICE_ID_TOTAL_CHARS
) * MAX_JSON_BYTES_PER_CHAR + ENVELOPE_BYTES
#: Longest question id accepted, in characters.
MAX_QUESTION_ID_CHARS = 200
#: The HTTP status of a refusal that names none a client could use.
_FALLBACK_STATUS = 502
#: Fields of a refusal that reach the page beside the code.
_REFUSAL_DETAIL = ("core_code", "state", "reason")
_METHOD_NOT_ALLOWED = "http-method-not-allowed"


def _refusal_status(status: object) -> bool:
    """An HTTP refusal status: an int (not a bool) from 400 to 599."""
    return isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599


def _id_batch(ids: object) -> bool:
    """A list of one to :data:`MAX_SEEN_IDS` ids."""
    return isinstance(ids, list) and 0 < len(ids) <= MAX_SEEN_IDS


def _parse_json_object(body: bytes) -> Optional[dict[str, Any]]:
    try:
        payload = json.loads(body.decode("utf-8")) if body else {}
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _key_of(payload: dict[str, Any]) -> tuple[bool, Optional[str]]:
    """``(valid, key)``: an absent key is valid and ``None``; a malformed one is not."""
    key = payload.get("idempotency_key")
    if key is None:
        return True, None
    return isinstance(key, str) and bool(_KEY.match(key)), key if isinstance(key, str) else None


class RunRoutes:
    """The run and arrival routes of the request handler (mixed into ``_Handler``)."""

    # The handler's own members this mixin uses (declared for readers and type checkers).
    _app: Any
    _read_body: Callable[..., Optional[bytes]]
    _send_json: Callable[..., None]
    _send_error: Callable[[int, str, str], None]
    _refuse_unread: Callable[[int, str, str], None]
    _text_refusal: Callable[[Any], bool]

    # -- /api/runs --------------------------------------------------------------------------
    def _runs_route(self, route: str, method: str) -> None:
        """Dispatch ``/api/runs``, ``/api/runs/{id}`` and ``/api/runs/{id}/{verb}``."""
        parts = route[len(RUNS_ROUTE) :].strip("/").split("/") if route != RUNS_ROUTE else []
        controls = self._app.controls
        if not parts:
            self._runs_read(method, "api.runs", controls.runs_list)
            return
        run_id = _run_id(parts[0])
        if run_id is None or len(parts) > 2 or route.endswith("/"):
            self._refuse_unread(404, UNKNOWN_RUN_ROUTE_CODE, NO_SUCH_ROUTE)
        elif len(parts) == 1:
            self._runs_read(method, "api.runs.show", controls.run_show, run_id)
        elif parts[1] == "events":
            self._runs_read(method, "api.runs.events", controls.run_events, run_id)
        elif parts[1] == "steer":
            self._run_post(method, "api.runs.steer", run_id, self._steer_args)
        elif parts[1] == "stop":
            self._run_post(method, "api.runs.stop", run_id, self._stop_args)
        elif parts[1] == "answer":
            self._run_post(method, "api.runs.answer", run_id, self._answer_args)
        else:
            self._refuse_unread(404, UNKNOWN_RUN_ROUTE_CODE, NO_SUCH_ROUTE)

    def _runs_read(self, method: str, label: str, action: Any, *args: Any) -> None:
        if method != "GET":
            self._refuse_unread(405, _METHOD_NOT_ALLOWED, "this route is GET only")
            return
        self._run_call(label, action, *args)

    def _run_post(self, method: str, label: str, run_id: str, build: Callable[..., Any]) -> None:
        """A POST: the body is read, shaped by *build* into ``(action, args)``, and sent."""
        if method != "POST":
            self._refuse_unread(405, _METHOD_NOT_ALLOWED, "this route is POST only")
            return
        body = self._read_body(limit=RUN_BODY_MAX_BYTES)
        if body is None:
            return
        payload = _parse_json_object(body)
        built = build(run_id, payload) if payload is not None else None
        if built is None:
            self._send_error(400, RUNS_BAD_REQUEST_CODE, "the body does not fit this route")
            return
        self._run_call(label, *built)

    def _steer_args(self, run_id: str, payload: dict[str, Any]) -> Optional[tuple[Any, ...]]:
        valid, key = _key_of(payload)
        message = payload.get("message")
        if not valid or not isinstance(message, str):
            return None
        return self._app.controls.run_steer, run_id, message, key

    def _stop_args(self, run_id: str, payload: dict[str, Any]) -> Optional[tuple[Any, ...]]:
        del payload  # a stop carries nothing: the run's own key makes a repeat the same cancel
        return self._app.controls.run_stop, run_id

    def _answer_args(self, run_id: str, payload: dict[str, Any]) -> Optional[tuple[Any, ...]]:
        valid, key = _key_of(payload)
        question_id = payload.get("question_id")
        if not valid or not isinstance(question_id, str):
            return None
        if len(question_id) == 0 or len(question_id) > MAX_QUESTION_ID_CHARS:
            return None
        said = {k: payload.get(k) for k in ("answer", "choice_ids", "decision")}
        return self._app.controls.run_answer, run_id, question_id, said, key

    def _run_call(self, label: str, action: Any, *args: Any) -> None:
        """Call one control and answer with what it returned."""
        app = self._app
        if action is None:
            app._degrade(RUNS_NOT_CONFIGURED_CODE, f"{label} is not configured")
            self._send_error(503, RUNS_NOT_CONFIGURED_CODE, "runs are not configured here")
            return
        outcome = app.call_control(label, action, *args, timeout_s=app.config.runs_timeout_s)
        if self._text_refusal(outcome):
            return
        result = outcome.result
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            app._degrade(RUNS_BAD_SHAPE_CODE, f"{label} answered a bad shape")
            self._send_error(502, RUNS_BAD_SHAPE_CODE, "the answer was malformed")
            return
        if result["ok"]:
            self._send_json(200, result)
            return
        self._send_refusal(result)

    def _send_refusal(self, result: dict[str, Any]) -> None:
        """A declared refusal: its code, its status, and the few fields that explain it."""
        status = result.get("http_status")
        if not _refusal_status(status):
            status = _FALLBACK_STATUS
        code = str(result.get("code") or RUNS_BAD_SHAPE_CODE)
        body: dict[str, Any] = {
            "ok": False,
            "code": code,
            "error": {"code": code, "message": "the request was refused"},
        }
        body.update({k: result[k] for k in _REFUSAL_DETAIL if k in result})
        self._send_json(status, body)

    # -- /api/arrivals ----------------------------------------------------------------------
    def _arrivals_route(self, route: str, method: str) -> None:
        controls = self._app.controls
        if route == ARRIVALS_ROUTE:
            self._arrivals_read(method, controls.arrivals_after)
        elif route == ARRIVALS_SEEN_ROUTE:
            self._arrivals_seen(method, controls.arrivals_seen)
        else:
            self._refuse_unread(404, UNKNOWN_RUN_ROUTE_CODE, NO_SUCH_ROUTE)

    def _arrivals_read(self, method: str, action: Any) -> None:
        """``GET /api/arrivals``: the arrivals after an id or a time, oldest first."""
        if method != "GET":
            self._refuse_unread(405, _METHOD_NOT_ALLOWED, "arrivals are read with GET")
            return
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=False)
        parsed = _arrivals_query(query)
        if parsed is None:
            self._send_error(
                400, RUNS_BAD_REQUEST_CODE, "after is an arrival id, since a time, unseen 0 or 1"
            )
            return
        self._run_call("api.arrivals", action, *parsed)

    def _arrivals_seen(self, method: str, action: Any) -> None:
        """``POST /api/arrivals/seen`` ``{"ids": [...]}``: mark arrivals seen."""
        if method != "POST":
            self._refuse_unread(405, _METHOD_NOT_ALLOWED, "marking seen is POST only")
            return
        body = self._read_body()
        if body is None:
            return
        payload = _parse_json_object(body)
        ids = payload.get("ids") if payload is not None else None
        if not _id_batch(ids):
            self._send_error(400, RUNS_BAD_REQUEST_CODE, 'the body must be {"ids": [...]}')
            return
        if not all(isinstance(i, str) and _ID.match(i) for i in ids):
            self._send_error(400, RUNS_BAD_REQUEST_CODE, "an arrival id is not an id")
            return
        self._run_call("api.arrivals.seen", action, ids)


def _run_id(segment: str) -> Optional[str]:
    try:
        decoded = unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return None
    return decoded if _ID.match(decoded) else None


def _arrivals_query(query: dict[str, list[str]]) -> Optional[tuple[Any, ...]]:
    """``(after, since, unseen_only)`` from a query string, or ``None`` when one is malformed."""
    after = query.get("after", [None])[0]
    since_text = query.get("since", [None])[0]
    unseen = query.get("unseen", ["0"])[0]
    if after is not None and not _ID.match(after):
        return None
    if unseen not in ("0", "1"):
        return None
    since: Optional[float] = None
    if since_text is not None:
        try:
            since = float(since_text)
        except ValueError:
            return None
        if not math.isfinite(since):
            return None
    return after, since, unseen == "1"
