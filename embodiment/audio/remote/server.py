"""The browser ear's server thread: start, serve, stop, status.

Moved out of :mod:`embodiment.audio.remote` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

One OS thread runs both directions
-------------------------------------
Unlike :class:`~embodiment.audio.host.HostEndpoint` (a real capture thread and
a real writer thread, because PortAudio's own API demands two blocking
streams), this module needs only ONE thread: an ``asyncio`` event loop, since
both directions here are already non-blocking I/O over the same socket. That
loop runs the ``websockets`` server, a per-connection reader, and one
playback sender task. :meth:`RemoteEndpoint.close`'s
:class:`~embodiment.audio.endpoint.EndpointCloseReport` therefore reports the
SAME observed thread-join outcome in both
``capture_thread_stopped``/``writer_thread_stopped`` — an honest
simplification stated here rather than left to look like two independently
verified threads.

"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from embodiment.audio.endpoint import EndpointCloseReport, EndpointDegradation
from embodiment.audio.remote.common import (
    _PENDING_CLAIM_MARGIN_S,
    DEGRADED_BIND_FAILED,
    DEGRADED_SECRET_IN_URL,
    DEGRADED_TRANSPORT_MISSING,
    SECRET_QUERY_PARAM,
)


class _RemoteServer:
    """The server loop, request handling, shutdown and status (mixin of :class:`RemoteEndpoint`)."""

    def _shutdown(self, deadline: float) -> EndpointCloseReport:
        deadline = max(0.0, float(deadline))
        start = time.monotonic()
        if self._closed:
            return self._last_close_report or EndpointCloseReport(True, True, 0, 0.0)

        samples_discarded = self.stop_playback()

        loop = self._loop
        stop_event = self._stop_event
        if loop is not None and stop_event is not None:
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass  # loop already stopped/closing

        thread = self._thread
        stopped = True
        if thread is not None:
            remaining = max(0.0, deadline - (time.monotonic() - start))
            thread.join(timeout=remaining)
            stopped = not thread.is_alive()

        self._attached = False
        self._closed = True
        self._connected = False
        elapsed = time.monotonic() - start
        report = EndpointCloseReport(
            capture_thread_stopped=stopped,
            writer_thread_stopped=stopped,
            samples_discarded=samples_discarded,
            elapsed_s=elapsed,
        )
        self._last_close_report = report
        return report

    # -- the server thread -----------------------------------------------

    def _run(self, ready: threading.Event) -> None:
        try:
            asyncio.run(self._serve(ready))
        except Exception as exc:  # noqa: BLE001  # the thread's top: record, never raise out
            # Round 4 finding 2: EVERY fault out of _serve is counted, not
            # just the first — a second fault after an earlier bind failure
            # (e.g. one raised during that failure's own teardown) used to
            # leave no trace at all, because the old guard only ever wrote
            # the FIRST EndpointDegradation and counted nothing.
            with self._lock:
                self._server_thread_fault_count += 1
            if self._bind_error is None:
                self._bind_error = EndpointDegradation(
                    DEGRADED_BIND_FAILED, f"{type(exc).__name__}: server thread raised"
                )
            ready.set()

    async def _serve(self, ready: threading.Event) -> None:

        try:
            from websockets.asyncio.server import serve
        except ImportError as exc:
            self._bind_error = EndpointDegradation(
                DEGRADED_TRANSPORT_MISSING, f"{type(exc).__name__}: websockets not installed"
            )
            ready.set()
            return

        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._playback_wake = asyncio.Event()

        try:
            server = await serve(
                self._handle_connection,
                self.config.host,
                self.config.port,
                process_request=self._process_request,
                process_response=self._process_response,
                open_timeout=self.config.handshake_open_timeout,
                ping_interval=self.config.ping_interval,
                ping_timeout=self.config.ping_timeout,
                close_timeout=self.config.close_handshake_timeout,
            )
        except OSError as exc:
            self._bind_error = EndpointDegradation(
                DEGRADED_BIND_FAILED, f"{type(exc).__name__}: could not bind listening socket"
            )
            ready.set()
            return

        self._server = server
        try:
            self._bound_port = server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        except (AttributeError, IndexError, OSError):
            self._bound_port = self.config.port
        sender = asyncio.get_running_loop().create_task(self._sender_loop())
        ready.set()
        try:
            await self._stop_event.wait()
        finally:
            sender.cancel()
            # gather(return_exceptions=True) hands the sender's own
            # CancelledError back as a RESULT (the expected outcome of the
            # cancel above) while a cancellation of THIS task still propagates
            # through the await, so nothing here swallows a caller's cancel.
            outcome = (await asyncio.gather(sender, return_exceptions=True))[0]
            if isinstance(outcome, Exception):  # an unexpected teardown fault, still recorded
                with self._lock:
                    self._send_errors += 1
            server.close()
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=5.0)
            except asyncio.TimeoutError:
                with self._lock:
                    self._send_errors += 1
            except Exception:  # noqa: BLE001  # best effort, still recorded
                with self._lock:
                    self._send_errors += 1

    # -- the HTTP-level gate (before any WebSocket frame exists) -------

    def _process_request(self, connection: Any, request: Any) -> Any:
        """Pre-handshake: only the fail-closed and one-peer-at-a-time checks.

        The secret itself is NEVER checked here (round 2 correction — see the
        module docstring): a query parameter is the wrong place for a
        credential, so the handshake carries none. A ``?secret=...`` query
        parameter, if a client sends one anyway, is ignored for
        authentication and only counted.
        """
        if not self.config.secret:
            return connection.respond(503, "no secret configured\n")

        try:
            query = urlsplit(request.path).query
            leaked = bool(parse_qs(query).get(SECRET_QUERY_PARAM))
        except Exception:  # noqa: BLE001  # a malformed path is not itself a refusal
            with self._lock:
                self._path_parse_errors += 1
            leaked = False
        if leaked:
            with self._lock:
                self._secret_in_url_count += 1
            self._degradation = EndpointDegradation(
                DEGRADED_SECRET_IN_URL,
                "a secret query parameter was ignored; the endpoint authenticates"
                " on the first message instead",
            )

        with self._lock:
            if self._connection is not None:
                self._rejected_busy_count += 1
                return connection.respond(503, "endpoint already has an active peer\n")
            if self._connection_pending and not self._pending_claim_is_stale_locked():
                self._rejected_busy_count += 1
                return connection.respond(503, "endpoint already has an active peer\n")
            if self._connection_pending:
                # Stale: the previous claim's handshake never reached the
                # handler and process_response never got a chance to notice
                # (round 4 finding 1's backstop — see
                # :data:`_PENDING_CLAIM_MARGIN_S`). Reclaim it for THIS
                # connection instead of refusing a perfectly good one.
                self._handshake_aborted_count += 1
            self._connection_pending = True
            self._connection_pending_since = self._clock()
            self._pending_connection = connection

        return None  # allow the handshake to proceed

    def _pending_claim_is_stale_locked(self) -> bool:
        """``True`` when the current pending claim outlived the handshake's
        own bound — must be called with :attr:`_lock` already held."""
        since = self._connection_pending_since
        if since is None:  # a REAL handler is running it now; never stale
            return False
        bound = self.config.handshake_open_timeout + _PENDING_CLAIM_MARGIN_S
        return (self._clock() - since) > bound

    def _process_response(self, connection: Any, request: Any, response: Any) -> Any:
        """Round 4 finding 1: release a pending claim the handler will never see.

        Runs at the end of EVERY handshake attempt this process's
        ``process_request`` saw — successful or not — including one that
        approved a client that then vanished before the ``101`` response
        could be sent. ``_handle_connection`` is only ever invoked for a
        handshake that reaches :data:`~websockets.protocol.State.OPEN`; a
        peer that aborts after being approved but before that never runs the
        handler at all, so nothing would otherwise clear
        :attr:`_connection_pending`, and this endpoint would refuse every
        later connection as "already has an active peer" until the process
        restarted. Only ever touches the claim THIS connection object itself
        made (``_pending_connection is connection``) — never another,
        still-legitimate connection's. Never alters the response.
        """
        from websockets.protocol import State

        with self._lock:
            if (
                self._pending_connection is connection
                and self._connection_pending
                and connection.state is not State.CONNECTING
            ):
                self._connection_pending = False
                self._connection_pending_since = None
                self._pending_connection = None
                self._handshake_aborted_count += 1
        return None

    # -- introspection -----------------------------------------------------

    def status(self) -> dict[str, object]:
        with self._lock:
            counters = {
                "frames_received": self._frames_received,
                "frames_muted_dropped": self._frames_muted_dropped,
                "frames_malformed": self._frames_malformed,
                "unknown_frames": self._unknown_frames,
                "session_updates_received": self._session_updates_received,
                "callback_errors": self._callback_errors,
                "send_errors": self._send_errors,
                "connection_drop_count": self._connection_drop_count,
                "unauthorized_connections": self._unauthorized_count,
                "secret_in_url_count": self._secret_in_url_count,
                "path_parse_errors": self._path_parse_errors,
                # round 5: exposed beside its sibling so a probe reading
                # this dict sees both one-peer-at-a-time counts together —
                # how many were refused outright vs. how many were an
                # abandoned handshake reclaimed instead of refused.
                "rejected_busy_count": self._rejected_busy_count,
                "handshake_aborted_count": self._handshake_aborted_count,
                "server_thread_fault_count": self._server_thread_fault_count,
                "control_sends_dropped": self._control_sends_dropped,
                "playback_overflow_count": self._playback_overflow_count,
                "playback_sent_bytes": self._playback_sent_bytes,
                "playback_stop_discarded_total": self._playback_stop_discarded_total,
                "playback_queued_bytes": self._playback_queued_bytes,
                "playback_clears_sent": self._playback_clears_sent,
            }
        return {
            "attached": self._attached,
            "capturing": self._capturing,
            "connected": self._connected,
            "playing": self.playing,
            "muted": self._muted,
            "closed": self._closed,
            "host": self.config.host,
            "port": self._bound_port,
            "degradation": self._degradation.to_dict() if self._degradation else None,
            "close_report": self._last_close_report.to_dict() if self._last_close_report else None,
            **counters,
            **self.pause_status(),
        }

    @property
    def bound_port(self) -> int:
        """The port actually listening — resolves a ``port=0`` request to its real value."""
        return self._bound_port

    def __repr__(self) -> str:
        return (
            f"RemoteEndpoint(host={self.config.host!r}, port={self.config.port!r}, "
            f"attached={self._attached}, connected={self._connected})"
        )
