"""The request handler's reading, library and history routes."""

from __future__ import annotations

from typing import Any, Callable, Optional
from urllib.parse import unquote

from embodiment.http.server_codes import (
    _READING_ID,
    BAD_REQUEST_CODE,
    CONVERSATION_NOT_FOUND_CODE,
    CONVERSATIONS_ROUTE,
    GET_ONLY_TEXT,
    HISTORY_NOT_CONFIGURED_CODE,
    LIBRARY_BAD_REQUEST_CODE,
    LIBRARY_BAD_SHAPE_CODE,
    LIBRARY_NOT_CONFIGURED_CODE,
    LIBRARY_NOT_FOUND_CODE,
    LIBRARY_ROUTE,
    LIBRARY_SEARCH_ROUTE,
    MALFORMED_MESSAGE,
    MEMORY_UNAVAILABLE_CODE,
    READING_ROUTE,
    TODOS_ROUTE,
    UNKNOWN_ROUTE_TEXT,
)
from embodiment.http.server_util import (
    _LIBRARY_READ_REFUSALS,
    _READING_ERRORS,
    _TODOS_READ_REFUSALS,
    _parse_item_id,
    _parse_object,
    _parse_query,
    _parse_reading_indexes,
    _safe_token,
)


class _HandlerLibrary:
    """The request handler's reading, library and history routes."""

    def _reading_route(self, route: str, method: str) -> None:
        """``GET /api/reading`` and ``/api/reading/{id}/{next|heard|clear}`` (embodiment#107).

        Behind the same guard as every ``/api/`` route (it runs before routing). The
        item's text reaches the page verbatim; no model is asked.
        """
        app = self._app
        config = app.config
        controls = app.controls
        if route == READING_ROUTE:
            if method != "GET":
                self._refuse_unread(405, "http-method-not-allowed", GET_ONLY_TEXT)
                return
            self._read_route(
                "api.reading",
                controls.reading_list,
                (),
                config.reading_timeout_s,
                "positions",
                refusals=_LIBRARY_READ_REFUSALS,
            )
            return
        parts = route[len(READING_ROUTE) + 1 :].split("/")
        verbs = {"next": "GET", "heard": "POST", "clear": "POST"}
        if len(parts) != 2 or parts[1] not in verbs:
            self._refuse_unread(404, "http-unknown-route", UNKNOWN_ROUTE_TEXT)
            return
        verb = parts[1]
        if method != verbs[verb]:
            self._refuse_unread(405, "http-method-not-allowed", f"{verb} is {verbs[verb]} only")
            return
        try:
            item_id = unquote(parts[0], errors="strict") if parts[0].isascii() else ""
        except UnicodeDecodeError:
            item_id = ""
        call = self._reading_call(verb, item_id)
        if call is None:
            return
        action, args = call
        if not _READING_ID.match(item_id):
            self._send_error(*_READING_ERRORS[LIBRARY_NOT_FOUND_CODE])
            return
        if action is None:
            app._degrade(LIBRARY_NOT_CONFIGURED_CODE, f"api.reading.{verb} is not configured")
            self._send_error(503, LIBRARY_NOT_CONFIGURED_CODE, "this is not configured here")
            return
        outcome = app.call_text(
            f"api.reading.{verb}", action, *args, timeout_s=config.reading_timeout_s
        )
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        self._reading_answer(verb, outcome.result)

    def _reading_call(self, verb: str, item_id: str) -> Optional[tuple[Any, tuple[Any, ...]]]:
        """The control and its arguments for *verb*; None once a refusal is sent."""
        controls = self._app.controls
        if verb == "next":
            indexes = _parse_reading_indexes(self.path)
            if indexes is None:
                self._send_error(
                    400, LIBRARY_BAD_REQUEST_CODE, "section and paragraph are integers"
                )
                return None
            return controls.reading_next, (item_id, *indexes)
        body = self._read_body()
        if body is None:
            return None
        if verb == "clear":
            return controls.reading_clear, (item_id,)
        payload = _parse_object(body)
        position = payload.get("position") if payload is not None else None
        if not isinstance(position, str) or not 0 < len(position) <= 64:
            self._send_error(400, BAD_REQUEST_CODE, 'the body must be {"position": "..."}')
            return None
        return controls.reading_heard, (item_id, position)

    def _reading_answer(self, verb: str, result: Any) -> None:
        refused = None
        if isinstance(result, dict) and "error" in result:
            refused = _READING_ERRORS.get(result.get("error"))
        if not isinstance(result, dict) or ("error" in result and refused is None):
            self._app._degrade(LIBRARY_BAD_SHAPE_CODE, f"api.reading.{verb} answered a bad shape")
            self._send_error(502, LIBRARY_BAD_SHAPE_CODE, MALFORMED_MESSAGE)
            return
        if refused is not None:
            self._send_error(*refused)
            return
        self._send_json(200, result)

    def _library_route(self, route: str, method: str) -> None:
        if route.startswith(TODOS_ROUTE + "/"):  # the one POST here: marking a to-do (d16)
            self._todo_set_route(route, method)
            return
        if method != "GET":
            self._refuse_unread(405, "http-method-not-allowed", GET_ONLY_TEXT)
            return
        app = self._app
        config = app.config
        controls = app.controls
        if route == CONVERSATIONS_ROUTE or route.startswith(CONVERSATIONS_ROUTE + "/"):
            self._history_route(route)
            return
        if route == TODOS_ROUTE:
            self._read_route(
                "api.todos",
                controls.todos,
                (),
                config.todos_timeout_s,
                "groups",
                MEMORY_UNAVAILABLE_CODE,
                refusals=_TODOS_READ_REFUSALS,
            )
            return
        if route == LIBRARY_ROUTE:
            self._read_route(
                "api.library",
                controls.library_list,
                (),
                config.library_timeout_s,
                "items",
                refusals=_LIBRARY_READ_REFUSALS,
            )
            return
        if route == LIBRARY_SEARCH_ROUTE:
            query = _parse_query(self.path)
            if query is None:
                self._send_error(400, LIBRARY_BAD_REQUEST_CODE, "q must be 1-200 characters")
                return
            self._read_route(
                "api.library.search",
                controls.library_search,
                (query,),
                config.library_search_timeout_s,
                "hits",
                refusals=_LIBRARY_READ_REFUSALS,
            )
            return
        item_id = _parse_item_id(route[len(LIBRARY_ROUTE) + 1 :])
        if item_id is None:
            self._send_error(400, LIBRARY_BAD_REQUEST_CODE, "the item id must be an integer")
            return
        self._read_route(
            "api.library.item",
            controls.library_get,
            (item_id,),
            config.library_item_timeout_s,
            "passages",
            item=True,
            refusals=_LIBRARY_READ_REFUSALS,
        )

    def _history_route(self, route: str) -> None:
        """The history pane's two reads, on the text pool under the library deadline."""
        app = self._app
        controls = app.controls
        timeout_s = app.config.library_timeout_s
        if route == CONVERSATIONS_ROUTE:
            self._read_route(
                "api.conversations",
                controls.conversations,
                (),
                timeout_s,
                "conversations",
                HISTORY_NOT_CONFIGURED_CODE,
            )
            return
        conversation_id = route[len(CONVERSATIONS_ROUTE) + 1 :]
        action = controls.conversation
        if action is None:
            app._degrade(HISTORY_NOT_CONFIGURED_CODE, "api.conversation is not configured")
            self._send_error(
                503, HISTORY_NOT_CONFIGURED_CODE, "this is not configured on this daemon"
            )
            return
        outcome = app.call_text("api.conversation", action, conversation_id, timeout_s=timeout_s)
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        result = outcome.result
        if not result:
            self._send_error(404, CONVERSATION_NOT_FOUND_CODE, "no such conversation")
            return
        if not (isinstance(result, dict) and isinstance(result.get("turns"), list)):
            app._degrade(LIBRARY_BAD_SHAPE_CODE, "api.conversation answered a bad shape")
            self._send_error(502, LIBRARY_BAD_SHAPE_CODE, MALFORMED_MESSAGE)
            return
        self._send_json(200, result)

    def _read_route(
        self,
        label: str,
        action: Optional[Callable[..., Any]],
        args: tuple[Any, ...],
        timeout_s: float,
        list_key: str,
        missing_code: str = LIBRARY_NOT_CONFIGURED_CODE,
        *,
        item: bool = False,
        refusals: Optional[dict[str, tuple[int, str]]] = None,
    ) -> None:
        """One GET read on the text pool: pass through what the callable returned,
        after checking it has the contract's shape. A ``code`` the callable answered
        that *refusals* names is sent as that error instead."""
        app = self._app
        if action is None:
            app._degrade(missing_code, f"{label} is not configured")
            self._send_error(503, missing_code, "this is not configured on this daemon")
            return
        outcome = app.call_text(label, action, *args, timeout_s=timeout_s)
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        result = outcome.result
        code = result.get("code") if isinstance(result, dict) else None
        refused = (refusals or {}).get(code) if isinstance(code, str) else None
        if refused is not None:
            self._send_error(refused[0], code, refused[1])
            return
        if item and not result:
            self._send_error(404, LIBRARY_NOT_FOUND_CODE, "no such library item")
            return
        valid = isinstance(result, dict) and isinstance(result.get(list_key), list)
        if valid and item:
            valid = isinstance(result.get("item"), dict)
        if not valid:
            app._degrade(LIBRARY_BAD_SHAPE_CODE, f"{_safe_token(label)} answered a bad shape")
            self._send_error(502, LIBRARY_BAD_SHAPE_CODE, MALFORMED_MESSAGE)
            return
        self._send_json(200, result)
