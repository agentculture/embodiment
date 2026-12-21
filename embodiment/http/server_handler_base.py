"""The request handler's plumbing: dispatch, replies, body reads."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any, Optional

from embodiment.http import arrival_default_routes as default_routes_module
from embodiment.http import push_routes as push_routes_module
from embodiment.http import run_routes as run_routes_module
from embodiment.http.server_codes import (
    _CLIP_CHUNK_BYTES,
    _CONTROL_ROUTES,
    _JSON_CONTENT_TYPE,
    _TEXT_ROUTES,
    BAD_REQUEST_CODE,
    BODY_TOO_LARGE_CODE,
    CHAT_ROUTE,
    CONTEXT_POINTS_ROUTE,
    INLET_ROUTE,
    LENGTH_REQUIRED_CODE,
    MODELS_ROUTE,
    PERSONAS_ROUTE,
    READING_ROUTE,
    STATUS_ROUTE,
    STREAM_ROUTE,
    UNKNOWN_ROUTE_TEXT,
)
from embodiment.http.server_util import _is_library_route, _under
from embodiment.safe_reason import describe_exception

if TYPE_CHECKING:
    from embodiment.http.server_app import DashboardServer


class _HandlerBase:
    """The request handler's plumbing: dispatch, replies, body reads."""

    @property
    def _app(self) -> "DashboardServer":
        return self.server.app  # type: ignore[attr-defined]

    def setup(self) -> None:  # noqa: D102  # stdlib hook
        super().setup()
        try:
            self.connection.settimeout(self._app.config.socket_timeout_s)
        except OSError as exc:
            del exc  # a socket that cannot take a timeout is about to fail anyway

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002  # stdlib signature
        """Never write an access log.

        A request line carries a path, a path can carry a query string, and a
        query string is attacker-controlled text. What a host needs instead is
        counted in :meth:`DashboardServer.status` — requests served, requests
        refused, refusals by code — which is the same information without the
        strings.
        """

    def do_GET(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        app = self._app
        try:
            decision = app.guard.check(method, self.path, self.headers)
            if not decision.allowed:
                app._count_refusal(decision.code)
                self._refuse_unread(decision.status, decision.code, decision.reason)
                return
            app._count_request()
            self._route(method, decision)
        except Exception as exc:  # noqa: BLE001  # a handler that raises kills a thread silently
            app._degrade(
                "http-request-failed",
                f"a request could not be answered: {describe_exception(exc)}",
            )
            self._safe_error(500, "http-request-failed", "the request could not be answered")

    def _route(self, method: str, decision: Any = None) -> None:
        route = self.path.split("?", 1)[0].split("#", 1)[0]
        if self._api_route(route, method, decision):
            return
        if method in ("POST", "PUT", "DELETE"):
            self._refuse_unread(405, "http-method-not-allowed", f"nothing here accepts a {method}")
            return
        self._static(route, head=method == "HEAD")

    def _api_route(self, route: str, method: str, decision: Any) -> bool:
        """Answer *route* if it is the stream, status or an ``/api/`` route; else False."""
        if route in (STREAM_ROUTE, STATUS_ROUTE):
            self._stream_or_status(route, method, decision)
            return True
        if route == READING_ROUTE or route.startswith(READING_ROUTE + "/"):
            self._reading_route(route, method)
            return True
        if self._d5_route(route, method):
            return True
        if _is_library_route(route):
            self._library_route(route, method)
            return True
        if route == PERSONAS_ROUTE or route.startswith(PERSONAS_ROUTE + "/"):
            self._personas_route(route, method)
            return True
        if route == MODELS_ROUTE:
            self._models_route(method)
            return True
        if route.startswith(CHAT_ROUTE + "/"):
            self._chat_result_route(route[len(CHAT_ROUTE) + 1 :], method)
            return True
        if route in _CONTROL_ROUTES:
            self._control_or_text(route, method)
            return True
        if route.startswith("/api/"):
            self._refuse_unread(404, "http-unknown-route", UNKNOWN_ROUTE_TEXT)
            return True
        return False

    def _d5_route(self, route: str, method: str) -> bool:
        """Answer *route* if it is one D5 added (the context's points, the inlet, runs, the
        default conversation for events, arrivals, push); else False. The default's route
        is asked before the arrivals', which it sits under."""
        if route == CONTEXT_POINTS_ROUTE:
            self._context_points_route(method)
        elif route == INLET_ROUTE:
            self._inlet_route(method)
        elif _under(route, run_routes_module.RUNS_ROUTE):
            self._runs_route(route, method)
        elif route == default_routes_module.ARRIVALS_DEFAULT_ROUTE:
            self._arrivals_default_route(method)
        elif _under(route, run_routes_module.ARRIVALS_ROUTE):
            self._arrivals_route(route, method)
        elif _under(route, push_routes_module.PUSH_ROUTE):
            self._push_route(route, method)
        else:
            return False
        return True

    def _control_or_text(self, route: str, method: str) -> None:
        if method != "POST":
            self._refuse_unread(405, "http-method-not-allowed", "this control is POST only")
        elif route in _TEXT_ROUTES:
            self._text_route(route)
        else:
            self._control(route)

    def _stream_or_status(self, route: str, method: str, decision: Any) -> None:
        if route == STREAM_ROUTE:
            if method != "GET":
                self._refuse_unread(405, "http-method-not-allowed", "the stream is GET only")
                return
            self._stream(decision)
            return
        if method not in ("GET", "HEAD"):
            self._refuse_unread(405, "http-method-not-allowed", "status is GET only")
            return
        self._status(head=method == "HEAD")

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        head: bool = False,
        extra: Optional[dict[str, str]] = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                # Said out loud, not only decided: a keep-alive client that is
                # not told will queue its next request on a socket about to
                # be closed under it (finding 8).
                self.send_header("Connection", "close")
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if not head:
                self.wfile.write(body)
        except OSError as exc:
            del exc  # the client is gone; there is nobody left to answer
            self.close_connection = True

    def _send_json(self, status: int, payload: dict[str, Any], *, head: bool = False) -> None:
        try:
            body = json.dumps(payload).encode("utf-8")
        except (TypeError, ValueError) as exc:
            self._app._degrade(
                "http-response-unserialisable",
                f"a response could not be encoded: {describe_exception(exc)}",
            )
            body = b'{"error": {"code": "http-response-unserialisable"}}'
            status = 500
        self._send(status, body, _JSON_CONTENT_TYPE, head=head)

    def _send_error(self, status: int, code: str, message: str) -> None:
        """``error.code`` and, for the web client's contract, ``code`` at the top too."""
        self._send_json(status, {"code": code, "error": {"code": code, "message": message}})

    def _refuse_unread(self, status: int, code: str, message: str) -> None:
        """An error answered BEFORE the request body was read.

        ``protocol_version`` is HTTP/1.1, so the socket stays open after an
        answer — and a body nobody read is still sitting in it, where the
        next ``handle_one_request`` parses it as a request line (the reviewer
        reproduced this live: a refused POST, then a valid GET on the same
        connection, answered 400 for the body's bytes). Draining the body
        instead would mean reading attacker-shaped bytes under the socket
        timeout for a request already refused; closing costs one reconnect
        and reads nothing. The unread bytes are discarded with the socket.
        """
        self.close_connection = True
        self._send_error(status, code, message)

    def _safe_error(self, status: int, code: str, message: str) -> None:
        """Answer even when the normal path is what failed. Never raises."""
        try:
            self._refuse_unread(status, code, message)
        except Exception as exc:  # noqa: BLE001  # last resort; the connection is closing
            del exc
            self.close_connection = True

    def _read_body(
        self,
        *,
        limit: Optional[int] = None,
        require_length: bool = False,
        read_deadline_s: Optional[float] = None,
    ) -> Optional[bytes]:
        """The body, or ``None`` when it was refused (the answer is already sent).

        ``limit`` overrides the generic bound; ``require_length`` refuses a request with no
        ``Content-Length`` (or a chunked one) with 411 before reading; ``read_deadline_s``
        bounds the whole read, not each ``recv``.
        """
        limit = self._app.config.max_body_bytes if limit is None else limit
        if require_length and (
            self.headers.get("Content-Length") is None
            or self.headers.get("Transfer-Encoding") is not None
        ):
            self._app._degrade(LENGTH_REQUIRED_CODE, "an upload carried no usable Content-Length")
            self._refuse_unread(411, LENGTH_REQUIRED_CODE, "a Content-Length is required")
            return None
        raw_length = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(str(raw_length).strip())
        except ValueError:
            self._app._degrade(BAD_REQUEST_CODE, "a request carried an unparseable Content-Length")
            self._refuse_unread(400, BAD_REQUEST_CODE, "Content-Length is not a number")
            return None
        if length < 0 or length > limit:
            self._app._degrade(
                BODY_TOO_LARGE_CODE, f"a request body exceeded the {limit}-byte bound"
            )
            self.close_connection = True
            self._send_error(413, BODY_TOO_LARGE_CODE, "the request body is too large")
            return None
        try:
            if read_deadline_s is None:
                return self.rfile.read(length) if length else b""
            return self._read_bounded(length, read_deadline_s)
        except OSError as exc:
            self._app._degrade(
                BAD_REQUEST_CODE, f"a request body could not be read: {describe_exception(exc)}"
            )
            self.close_connection = True
            return None

    def _read_bounded(self, length: int, deadline_s: float) -> Optional[bytes]:
        """*length* bytes inside a TOTAL deadline. ``None`` (answered) when it is not met.

        The deadline is enforced on every read, not between them: ``rfile.read(n)``
        blocks until *n* bytes arrive, so a client dripping one byte under the socket
        timeout could hold one 64 KiB read for hours (review round d6). Each read is
        a single ``read1`` (at most one ``recv``) under a socket timeout of the time
        left, and the connection's own timeout is restored afterwards.
        """
        end = time.monotonic() + deadline_s
        chunks: list[bytes] = []
        remaining = length
        restore = self._socket_timeout()
        try:
            while remaining > 0:
                chunk = self._read_chunk(min(_CLIP_CHUNK_BYTES, remaining), end)
                if chunk is None:
                    return self._refuse_slow_upload()
                if not chunk:
                    self._app._degrade(
                        BAD_REQUEST_CODE, "an upload ended before its Content-Length"
                    )
                    self.close_connection = True
                    self._send_error(400, BAD_REQUEST_CODE, "the upload was cut short")
                    return None
                chunks.append(chunk)
                remaining -= len(chunk)
        finally:
            self._set_socket_timeout(restore)
        return b"".join(chunks)

    def _read_chunk(self, size: int, end: float) -> Optional[bytes]:
        """Up to *size* bytes from ONE read, or ``None`` when the deadline passed first."""
        left = end - time.monotonic()
        if left <= 0:
            return None
        self._set_socket_timeout(left)
        read = getattr(self.rfile, "read1", self.rfile.read)
        try:
            return read(size)
        except TimeoutError:
            return None

    def _refuse_slow_upload(self) -> None:
        self._app._degrade(BAD_REQUEST_CODE, "an upload was not received in time")
        self.close_connection = True
        self._send_error(408, BAD_REQUEST_CODE, "the upload took too long")
        return None

    def _socket_timeout(self) -> Optional[float]:
        gettimeout = getattr(self.connection, "gettimeout", None)
        return gettimeout() if callable(gettimeout) else None

    def _set_socket_timeout(self, value: Optional[float]) -> None:
        settimeout = getattr(self.connection, "settimeout", None)
        if callable(settimeout):
            settimeout(value)
