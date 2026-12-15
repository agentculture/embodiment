"""The push routes (D5 t24; c47, h35): the page reads the public key and subscribes.

A mixin of the dashboard's request handler (:class:`embodiment.http.server._Handler`), like
:mod:`embodiment.http.run_routes`. Every route is under ``/api/``, so the guard has already
answered 401 before any of this runs.

=============================  ======  ==================================================
route                          method  answers
=============================  ======  ==================================================
``/api/push/key``              GET     ``{"ok", "public_key"}`` (the VAPID public key)
``/api/push/subscribe``        POST    the browser's ``PushSubscription`` JSON (``endpoint``,
                                       ``keys``) -> ``{"ok", "id"}``; stored before it says ok
``/api/push/unsubscribe``      POST    ``{"endpoint"}`` -> ``{"ok", "removed"}``
=============================  ======  ==================================================

Push is off (503 ``push-not-configured``) unless ``EMBODIMENT_WEB_PUSH=on`` and a public
hostname are both set (a service worker needs a secure origin; the hostname alone does not
turn push on). A refusal is ``{"ok": false, "code", "error": {...}}``. The
endpoint is a capability to send to a browser: it is never echoed, logged or put in a status.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.http.run_routes import (
    NO_SUCH_ROUTE,
    RUNS_BAD_REQUEST_CODE,
    UNKNOWN_RUN_ROUTE_CODE,
    _parse_json_object,
)

PUSH_ROUTE = "/api/push"
PUSH_KEY_ROUTE = PUSH_ROUTE + "/key"
PUSH_SUBSCRIBE_ROUTE = PUSH_ROUTE + "/subscribe"
PUSH_UNSUBSCRIBE_ROUTE = PUSH_ROUTE + "/unsubscribe"

#: The push controls are not bound (push off): every push route says so.
PUSH_NOT_CONFIGURED_CODE = "push-not-configured"
#: A subscription is small: its endpoint (2048 characters) and two keys, as escaped JSON.
PUSH_BODY_MAX_BYTES = 8192
_METHOD_NOT_ALLOWED = "http-method-not-allowed"


class PushRoutes:
    """The push routes of the request handler (mixed into ``_Handler``)."""

    _app: Any
    _read_body: Callable[..., Optional[bytes]]
    _send_error: Callable[[int, str, str], None]
    _refuse_unread: Callable[[int, str, str], None]
    _run_call: Callable[..., None]

    def _push_route(self, route: str, method: str) -> None:
        controls = self._app.controls
        table = {
            PUSH_KEY_ROUTE: ("GET", controls.push_key),
            PUSH_SUBSCRIBE_ROUTE: ("POST", controls.push_subscribe),
            PUSH_UNSUBSCRIBE_ROUTE: ("POST", controls.push_unsubscribe),
        }
        entry = table.get(route)
        if entry is None:
            self._refuse_unread(404, UNKNOWN_RUN_ROUTE_CODE, NO_SUCH_ROUTE)
            return
        want, action = entry
        if method != want:
            self._refuse_unread(405, _METHOD_NOT_ALLOWED, f"this route is {want} only")
        elif action is None:
            self._app._degrade(PUSH_NOT_CONFIGURED_CODE, f"{route} is not configured")
            self._send_error(503, PUSH_NOT_CONFIGURED_CODE, "push is not configured here")
        elif method == "GET":
            self._run_call("api.push.key", action)
        else:
            self._push_post(route, action)

    def _push_post(self, route: str, action: Callable[..., Any]) -> None:
        body = self._read_body(limit=PUSH_BODY_MAX_BYTES)
        if body is None:
            return
        payload = _parse_json_object(body)
        if payload is None or (route == PUSH_UNSUBSCRIBE_ROUTE and "endpoint" not in payload):
            self._send_error(400, RUNS_BAD_REQUEST_CODE, "the body does not fit this route")
        elif route == PUSH_UNSUBSCRIBE_ROUTE:
            self._run_call("api.push.unsubscribe", action, payload["endpoint"])
        else:
            self._run_call("api.push.subscribe", action, payload)
