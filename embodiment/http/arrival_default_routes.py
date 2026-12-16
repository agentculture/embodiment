"""The default conversation's route (owner decision, 2026-12-15).

A mixin of the dashboard's request handler (:class:`embodiment.http.server._Handler`), like
:mod:`embodiment.http.run_routes`. The route is under ``/api/``, so the guard (the install
secret, or Cloudflare Access on the public host) has already answered 401 before any of this
runs; the inlet's own credential opens it in neither method.

=============================  ======  =====================================================
route                          method  answers
=============================  ======  =====================================================
``/api/arrivals/default``      GET     ``{"ok", "conversation_id" (string or null), "exists"}``
``/api/arrivals/default``      POST    ``{"conversation_id": "<id>"}`` (move) or
                                       ``{"new": true}`` (open a new one) -> the same shape
=============================  ======  =====================================================

A refusal is ``{"ok": false, "code", "error": {"code", "message"}}``: 400 ``http-bad-request``
for a body that is neither form, 404 ``arrivals-default-missing`` for a move to a conversation
Gwen does not have (or ``{"live": true}`` when the daemon has no live conversation), 409
``arrivals-default-agent`` for a move to one another agent holds over the mesh, 503
``arrivals-default-open-failed`` or ``arrivals-default-save-failed``, and 503
``arrivals-default-not-configured`` when the controls are not bound. A refused change changes
nothing; arrivals already stored stay where they are.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.arrivals.default import valid_id
from embodiment.arrivals.inlet import ARRIVALS_DEFAULT_NOT_CONFIGURED_CODE
from embodiment.http.run_routes import ARRIVALS_ROUTE, RUNS_BAD_REQUEST_CODE, _parse_json_object

ARRIVALS_DEFAULT_ROUTE = ARRIVALS_ROUTE + "/default"
#: The body is one id (at most 160 characters) or ``{"new": true}``: 1 KiB is ample.
DEFAULT_BODY_MAX_BYTES = 1024
_METHOD_NOT_ALLOWED = "http-method-not-allowed"
_NEW = "new"
_LIVE = "live"
_CONVERSATION = "conversation_id"
_BODY_HINT = 'the body is {"conversation_id": id}, {"new": true} or {"live": true}'


def _change(payload: Optional[dict[str, Any]]) -> Optional[tuple[str, Optional[str]]]:
    """``("move", id)``, ``("new", None)`` or ``("live", None)`` from a body of exactly one of
    the three forms (each key is only ever ``true``, or a valid id)."""
    if payload is None or len(payload) != 1:
        return None
    if payload.get(_NEW) is True:
        return _NEW, None
    if payload.get(_LIVE) is True:
        return _LIVE, None
    conversation = payload.get(_CONVERSATION)
    return ("move", conversation) if valid_id(conversation) else None


class ArrivalDefaultRoutes:
    """``/api/arrivals/default`` of the request handler (mixed into ``_Handler``)."""

    _app: Any
    _read_body: Callable[..., Optional[bytes]]
    _send_error: Callable[[int, str, str], None]
    _refuse_unread: Callable[[int, str, str], None]
    _run_call: Callable[..., None]

    def _arrivals_default_route(self, method: str) -> None:
        controls = self._app.controls
        if method not in ("GET", "POST"):
            self._refuse_unread(405, _METHOD_NOT_ALLOWED, "this route is GET or POST only")
            return
        bound = (
            controls.arrivals_default_get,
            controls.arrivals_default_move,
            controls.arrivals_default_new,
            controls.arrivals_default_live,
        )
        if any(action is None for action in bound):
            self._app._degrade(ARRIVALS_DEFAULT_NOT_CONFIGURED_CODE, "the default is not bound")
            self._send_error(503, ARRIVALS_DEFAULT_NOT_CONFIGURED_CODE, "not configured here")
            return
        if method == "GET":
            self._run_call("api.arrivals.default", controls.arrivals_default_get)
            return
        body = self._read_body(limit=DEFAULT_BODY_MAX_BYTES)
        if body is None:
            return
        change = _change(_parse_json_object(body))
        if change is None:
            self._send_error(400, RUNS_BAD_REQUEST_CODE, _BODY_HINT)
        elif change[0] == _NEW:
            self._run_call("api.arrivals.default.new", controls.arrivals_default_new)
        elif change[0] == _LIVE:
            self._run_call("api.arrivals.default.live", controls.arrivals_default_live)
        else:
            self._run_call("api.arrivals.default.move", controls.arrivals_default_move, change[1])
