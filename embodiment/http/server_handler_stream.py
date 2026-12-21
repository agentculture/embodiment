"""The request handler's status, static and stream routes."""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any, Optional

from embodiment.http import guard as guard_module
from embodiment.http.server_codes import (
    _CONTENT_TYPES,
    _DEFAULT_CONTENT_TYPE,
    NO_BUS_CODE,
    NO_DASHBOARD_CODE,
    NO_DASHBOARD_PAGE,
    SECRET_IN_STREAM_CODE,
    STATIC_REFUSED_CODE,
    STATIC_UNREADABLE_CODE,
    STREAM_EXPIRED_REASON,
    STREAM_FAILED_CODE,
    STREAM_WRITE_TIMEOUT_CODE,
    TOO_MANY_STREAMS_CODE,
)
from embodiment.http.server_request import _resolve_static
from embodiment.http.server_util import _REFUSED, _safe_token
from embodiment.safe_reason import describe_exception


class _HandlerStream:
    """The request handler's status, static and stream routes."""

    def _status(self, *, head: bool) -> None:
        app = self._app
        # The same bounded path as every other control (lesson 8, one code
        # path): a status snapshot that hangs is exactly as able to pin a
        # thread as a start/stop that hangs.
        outcome = app.call_control("api.status", app.controls.status)
        if not outcome.ok:
            self._send_error(outcome.status, outcome.code, outcome.message)
            return
        self._send_json(200, {"daemon": outcome.result, "http": app.status()}, head=head)

    def _static(self, route: str, *, head: bool) -> None:
        app = self._app
        dist = app.dist_dir
        if dist is None or not dist.is_dir():
            app._degrade(NO_DASHBOARD_CODE, "no web/dist directory is present to serve")
            self._send(
                200, NO_DASHBOARD_PAGE.encode("utf-8"), "text/plain; charset=utf-8", head=head
            )
            return
        resolved = _resolve_static(dist, route)
        if resolved is _REFUSED:
            app._degrade(STATIC_REFUSED_CODE, "a static path pointed outside web/dist")
            self._send_error(403, STATIC_REFUSED_CODE, "that path is not inside the dashboard")
            return
        if resolved is None or not isinstance(resolved, Path):
            self._send_error(404, "http-not-found", "no such file")
            return
        try:
            body = resolved.read_bytes()
        except OSError as exc:
            app._degrade(
                STATIC_UNREADABLE_CODE,
                f"a dashboard file could not be read: {describe_exception(exc)}",
            )
            self._send_error(404, "http-not-found", "no such file")
            return
        content_type = _CONTENT_TYPES.get(resolved.suffix.lower(), _DEFAULT_CONTENT_TYPE)
        self._send(200, body, content_type, head=head)

    def _stream(self, decision: Any = None) -> None:
        app = self._app
        bus = app.bus
        if bus is None:
            app._degrade(NO_BUS_CODE, "the stream was requested and no event bus is wired in")
            self._send_error(503, NO_BUS_CODE, "no event bus is attached to this server")
            return
        if app.closed:
            self._send_error(503, "http-shutting-down", "the server is shutting down")
            return
        if not app._acquire_stream():
            app._degrade(
                TOO_MANY_STREAMS_CODE,
                f"the {app.config.max_streams}-stream bound refused another subscriber",
            )
            self._send_error(503, TOO_MANY_STREAMS_CODE, "too many event streams are open")
            return
        subscription = None
        try:
            subscription = bus.subscribe(include_speech=app.config.include_speech)
            app._track(subscription)
            self._pump(subscription, self._expiry(decision))
        except Exception as exc:  # noqa: BLE001  # a dead stream must not kill the daemon
            app._degrade(STREAM_FAILED_CODE, f"a stream ended: {describe_exception(exc)}")
        finally:
            if subscription is not None:
                app._untrack(subscription)
                try:
                    bus.unsubscribe(subscription)
                except Exception as exc:  # noqa: BLE001  # teardown of a detached subscription
                    app._degrade(
                        STREAM_FAILED_CODE,
                        f"a stream could not be unsubscribed: {describe_exception(exc)}",
                    )
            app._release_stream()
            self.close_connection = True

    def _expiry(self, decision: Any) -> Optional[float]:
        """When this stream must end (epoch seconds), or ``None`` for "never".

        A secret-admitted stream does not expire. An Access-admitted one ends when the
        assertion's ``exp`` passes - or, when the verifier reported none, after
        :attr:`ServerConfig.access_stream_max_s` (the conservative choice).
        """
        if getattr(decision, "admitted_by", "") != guard_module.ADMITTED_BY_ACCESS:
            return None
        config = self._app.config
        exp = getattr(decision, "expires_at", None)
        if isinstance(exp, (int, float)) and math.isfinite(exp):
            return float(exp)
        return config.wall_clock() + config.access_stream_max_s

    def _pump(self, subscription: Any, expires_at: Optional[float] = None) -> None:
        """Write events until the client goes, the server stops, it breaks, or its token expires."""
        app = self._app
        self._open_stream_response()
        if not self._write(": stream open\n\n"):
            return
        last_write: Optional[float] = time.monotonic()
        while last_write is not None and not app.stopping:
            last_write = self._pump_once(subscription, expires_at, last_write)

    def _pump_once(
        self, subscription: Any, expires_at: Optional[float], last_write: float
    ) -> Optional[float]:
        """One wait and what it brought. The new last-write time, or ``None`` to stop."""
        wait_s = self._stream_wait(expires_at)
        if wait_s is None:
            return None
        event = subscription.get(timeout=wait_s)
        now = time.monotonic()
        if event is None:
            if now - last_write < self._app.config.keepalive_s:
                return last_write
            return now if self._write(": keepalive\n\n") else None
        written = self._emit(event)
        if written is False:
            return None
        return now if written else last_write

    def _open_stream_response(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.close_connection = True

    def _stream_wait(self, expires_at: Optional[float]) -> Optional[float]:
        """How long the next ``get`` may wait; ``None`` once the token expired (said so)."""
        config = self._app.config
        if expires_at is None:
            return config.stream_poll_s
        left = expires_at - config.wall_clock()
        if left <= 0:
            self._app._count_stream_expired()
            self._write(f": {STREAM_EXPIRED_REASON}\n\n")
            return None
        return min(config.stream_poll_s, max(0.01, left))

    def _emit(self, event: Any) -> Optional[bool]:
        """Write one event: ``True`` written, ``None`` dropped (a secret), ``False`` gone."""
        app = self._app
        payload = event.to_json()
        if any(form in payload for form in app.redaction_forms):
            app._count_secret_drop()
            app._degrade(
                SECRET_IN_STREAM_CODE,
                "an event carrying a configured secret was dropped from the stream",
            )
            return None
        frame = f"event: {_safe_token(event.kind)}\nid: {int(event.seq)}\ndata: {payload}\n\n"
        if not self._write(frame):
            return False
        app._count_event()
        return True

    def _write(self, text: str) -> bool:
        """``True`` when the client took it. A disconnect is normal, not a fault."""
        try:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
            return True
        except TimeoutError:
            # The client is still connected and has stopped reading: its
            # receive window is full and the write blocked past the socket
            # timeout. Recorded, because a wedged dashboard looks exactly
            # like a healthy one from the outside.
            self._app._count_stream_timeout()
            self._app._degrade(
                STREAM_WRITE_TIMEOUT_CODE,
                "a stream was dropped after a write blocked past the socket timeout",
            )
            return False
        except (BrokenPipeError, ConnectionResetError):
            # An ordinary disconnect. Counted, not recorded: a browser tab
            # closing is not a degradation.
            self._app._count_disconnect()
            return False
        except OSError as exc:
            self._app._degrade(
                STREAM_FAILED_CODE, f"a stream write failed: {describe_exception(exc)}"
            )
            return False
