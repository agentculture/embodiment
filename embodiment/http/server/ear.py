"""``GET /api/ear``: the device ear's WebSocket, relayed to a loopback endpoint (d8).

Why a relay on the dashboard's own port
---------------------------------------
The tunnel forwards only the dashboard's port, and the page on the public hostname holds no
install secret: it is admitted by the Cloudflare Access assertion the edge adds to every
request, the upgrade included. So the device ear is served from the page's own origin, as a
route of this server, and the request has already passed :mod:`embodiment.http.guard` (Host,
Origin, then the install secret, or the Access assertion on the public hostname) before this
module sees it. The audio itself is handled by the tested
:class:`~embodiment.audio.remote.RemoteEndpoint`, bound to loopback; this module only relays
frames between the two sockets. The endpoint's first-message secret is made per connection
by the daemon and sent only here, to loopback: the browser sends none, and an ``auth``
message it sends anyway is dropped before it reaches the endpoint.

Order: the upgrade is validated, then the daemon's lease is taken (attaching the ear), then
the endpoint is dialled and must answer ``session.created``, and only then does the browser
get its ``101``. Every refusal before that is an ordinary JSON error, counted in the
server's ``refusals_by_code`` like the guard's. When either side ends, both are closed and
the lease is released, which detaches the ear if it is still this one.
"""

from __future__ import annotations

import json
import socket
import struct
import threading
from typing import Any

from embodiment.http.server.codes import UNKNOWN_ROUTE_TEXT
from embodiment.safe_reason import describe_exception

EAR_NOT_UPGRADE_CODE = "http-ear-not-upgrade"
EAR_UNAVAILABLE_CODE = "http-ear-unavailable"
EAR_ENDPOINT_FAILED_CODE = "http-ear-endpoint-failed"
#: Bound on the dial to the loopback endpoint and on its ``session.created``.
EAR_DIAL_TIMEOUT_S = 5.0
#: The largest message either side may send: a 40 ms frame is about 2.6 KB of base64.
EAR_MAX_MESSAGE_BYTES = 1 << 20
#: How long the browser's closing handshake may take before the socket is dropped.
EAR_CLOSE_TIMEOUT_S = 2.0
#: Keepalive on the browser's side, as the endpoint's own (20 s / 20 s): a phone that leaves
#: the network with no FIN while Gwen is silent ends the relay (and frees the ear) within
#: about 40 s instead of holding it for ever.
EAR_PING_INTERVAL_S = 20.0
EAR_PING_TIMEOUT_S = 20.0
#: The longest one send to the browser may block (the kernel's ``SO_SNDTIMEO``; reads are not
#: bounded by it): a browser that stops reading fails the send instead of holding the
#: connection's lock, so closing the relay and the server's shutdown stay bounded.
EAR_SEND_TIMEOUT_S = 10.0
_AUTH_TYPE = "auth"
#: The route (the daemon's :mod:`embodiment.daemon.device_voice` names it from here).
EAR_ROUTE = "/api/ear"


def _is_auth(message: Any) -> bool:
    """Whether *message* is the wire's ``auth`` event (the browser ear sends one first)."""
    try:
        payload = json.loads(message)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("type") == _AUTH_TYPE


class EarRelay:
    """Two open sockets and the frames between them. :meth:`close` ends both; never raises."""

    def __init__(self, browser: Any, upstream: Any, lease: Any) -> None:
        self._browser = browser
        self._upstream = upstream
        self._lease = lease
        self.auth_dropped = 0

    def run(self) -> None:
        """Pump until either side ends, then close both. Blocks the calling thread."""
        inbound = threading.Thread(target=self._pump_in, name="embodiment-ear-in", daemon=True)
        inbound.start()
        try:
            for message in self._upstream:
                self._browser.send(message)
                self._lease.count_out()
        except Exception as exc:  # noqa: BLE001  # either side going away ends the relay
            del exc
        finally:
            self.close()
            inbound.join(EAR_CLOSE_TIMEOUT_S + 1.0)

    def _pump_in(self) -> None:
        try:
            for message in self._browser:
                if _is_auth(message):
                    self.auth_dropped += 1
                    continue
                self._upstream.send(message)
                self._lease.count_in()
        except Exception as exc:  # noqa: BLE001  # either side going away ends the relay
            del exc
        finally:
            self.close()

    def close(self) -> None:
        for side in (self._upstream, self._browser):
            try:
                side.close()
            except Exception as exc:  # noqa: BLE001  # a socket already gone is closed
                del exc


def _bound_sends(sock: Any, seconds: float) -> None:
    """Make a blocking send on *sock* give up after *seconds* (reads stay unbounded)."""
    whole = int(seconds)
    micro = int((seconds - whole) * 1_000_000)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", whole, micro))


def _open_upstream(lease: Any) -> Any:
    """The loopback endpoint's connection (a context manager), or ``None`` if unreachable."""
    from websockets.sync.client import connect  # pylint: disable=import-outside-toplevel

    try:
        return connect(
            f"ws://127.0.0.1:{lease.port}",
            open_timeout=EAR_DIAL_TIMEOUT_S,
            close_timeout=EAR_CLOSE_TIMEOUT_S,
            max_size=EAR_MAX_MESSAGE_BYTES,
        )
    except Exception as exc:  # noqa: BLE001  # any failure to reach it is the same refusal
        del exc
        return None


def _authenticate(upstream: Any, lease: Any) -> Any:
    """Send the endpoint its first message; its ``session.created``, or ``None``."""
    try:
        upstream.send(lease.auth_message())
        return upstream.recv(timeout=EAR_DIAL_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001  # refused, closed or silent: the same refusal
        del exc
        return None


class _HandlerEar:
    """The request handler's ``GET /api/ear``."""

    def _ear_route(self, method: str) -> None:
        opener = self._app.controls.device_ear
        if opener is None:
            # The lane is off: exactly the answer any unknown /api/ path gets.
            self._refuse_unread(404, "http-unknown-route", UNKNOWN_ROUTE_TEXT)
            return
        if method != "GET":
            self._ear_refuse(405, "http-method-not-allowed", "the ear is a WebSocket upgrade")
            return
        protocol, response = self._ear_handshake()
        if protocol is None:
            self._ear_refuse(400, EAR_NOT_UPGRADE_CODE, "this route takes a WebSocket upgrade")
            return
        lease = self._ear_lease(opener)
        if lease is None:
            return
        try:
            connection = _open_upstream(lease)
            if connection is None:
                self._ear_unreachable(lease)
                return
            with connection as upstream:
                first = _authenticate(upstream, lease)
                if first is None:
                    self._ear_unreachable(lease)
                    return
                self._ear_serve(protocol, response, upstream, first, lease)
        finally:
            lease.close()

    def _ear_unreachable(self, lease: Any) -> None:
        """The endpoint did not answer: give the ear back first, then refuse."""
        lease.close()
        self._ear_refuse(502, EAR_ENDPOINT_FAILED_CODE, "the ear endpoint did not answer")

    def _ear_refuse(self, status: int, code: str, message: str) -> None:
        self._app._count_refusal(code)
        self._refuse_unread(status, code, message)

    def _ear_handshake(self) -> tuple[Any, Any]:
        """The parsed upgrade: ``(protocol, 101 response)``, or ``(None, None)`` if not one.

        The request line and headers the stdlib already read are handed to the protocol as
        bytes, so its parser has consumed the request and reads frames from here on.
        """
        from websockets.server import ServerProtocol  # pylint: disable=import-outside-toplevel

        protocol = ServerProtocol(max_size=EAR_MAX_MESSAGE_BYTES)
        try:
            head = [f"GET {self.path} HTTP/1.1"]
            head.extend(f"{name}: {value}" for name, value in self.headers.items())
            protocol.receive_data(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
            requests = protocol.events_received()
            response = protocol.accept(requests[0])
        except Exception as exc:  # noqa: BLE001  # a request it cannot parse is not an upgrade
            del exc
            return None, None
        if response.status_code != 101:
            return None, None
        return protocol, response

    def _ear_lease(self, opener: Any) -> Any:
        """The daemon's lease on the ear, or ``None`` once the refusal is answered."""
        try:
            outcome = opener()
        except Exception as exc:  # noqa: BLE001  # a control that raises refuses
            self._app._degrade(
                EAR_UNAVAILABLE_CODE, f"the device ear did not open: {describe_exception(exc)}"
            )
            outcome = None
        if isinstance(outcome, dict) and outcome.get("ok") and outcome.get("lease") is not None:
            return outcome["lease"]
        code = outcome.get("code") if isinstance(outcome, dict) else None
        status = outcome.get("http_status") if isinstance(outcome, dict) else None
        self._ear_refuse(
            status if isinstance(status, int) and 400 <= status < 600 else 503,
            code if isinstance(code, str) and code else EAR_UNAVAILABLE_CODE,
            "the device ear is not available",
        )
        return None

    def _ear_serve(
        self, protocol: Any, response: Any, upstream: Any, first: Any, lease: Any
    ) -> None:
        """Answer ``101``, forward ``session.created``, then relay until either side ends."""
        from websockets.sync.connection import (  # pylint: disable=import-outside-toplevel
            Connection,
        )

        self.close_connection = True
        sock = self.connection
        try:
            protocol.send_response(response)
            sock.settimeout(None)
            _bound_sends(sock, EAR_SEND_TIMEOUT_S)
            sock.sendall(b"".join(protocol.data_to_send()))
            browser = Connection(
                sock,
                protocol,
                ping_interval=EAR_PING_INTERVAL_S,
                ping_timeout=EAR_PING_TIMEOUT_S,
                close_timeout=EAR_CLOSE_TIMEOUT_S,
            )
            browser.start_keepalive()
        except Exception as exc:  # noqa: BLE001  # the browser left during the handshake
            del exc
            upstream.close()
            return
        relay = EarRelay(browser, upstream, lease)
        app = self._app
        app._track(relay)
        if app.stopping:
            # Tracked after shutdown took its list: nothing else would close it.
            relay.close()
            app._untrack(relay)
            return
        try:
            browser.send(first)
            relay.run()
        except Exception as exc:  # noqa: BLE001  # the browser left before the first frame
            del exc
            relay.close()
        finally:
            app._untrack(relay)
