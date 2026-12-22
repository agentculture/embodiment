"""The browser ear's authentication and one-connection handling.

Moved out of :mod:`embodiment.audio.remote` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Authentication: the first message, never the URL (round 2 correction)
-------------------------------------------------------------------------
A browser's native ``WebSocket`` constructor cannot set a custom header, so
the bearer-header scheme :mod:`embodiment.realtime.client` uses when DIALING
OUT is not available to a page dialing IN — but a query parameter is the
WRONG substitute: a connect URL lands in a reverse proxy's and
``cloudflared``'s access logs, in browser history, and in a ``Referer``
header on the next same-origin navigation, none of which this repo's privacy
constraints permit for a credential (and it is exactly why ``t16``'s daemon
guard takes the install secret as a bearer header rather than a query
parameter). So the handshake carries no secret at all: ``process_request``
only enforces the pre-handshake fail-closed case (no secret configured at
all — :data:`DEGRADED_NO_SECRET`, HTTP ``503``) and the one-peer-at-a-time
limit. Once the WebSocket handshake completes, :meth:`RemoteEndpoint`
accepts exactly ONE JSON message before anything else is processed:
``{"type": "auth", "secret": "..."}``, read under a bounded deadline
(:attr:`RemoteEndpointConfig.auth_deadline`, default 5 s). A wrong secret, a
missing one, a malformed first message, a first message of any other
``type``, or nothing arriving inside the deadline, all close the socket with
WebSocket close code ``1008`` (policy violation) and record exactly one
:data:`DEGRADED_UNAUTHORIZED` — never with the supplied value in the reason,
which stays a static phrase (wave 1 lesson 5), and never having accepted a
single audio frame: :meth:`_on_client_message` is not reachable until
:meth:`_authenticate` returns ``True``. The secret comparison is
constant-time (:func:`hmac.compare_digest`). A ``?secret=...`` query
parameter, if a misconfigured client still sends one, is never read for
authentication — it is simply ignored — but its presence IS counted
(:data:`DEGRADED_SECRET_IN_URL`, ``secret_in_url_count`` in :meth:`status`)
so a client still doing it the old, log-leaking way is visible to a host
without being treated as a security event on its own.

One connection at a time
-------------------------
A second browser dialing in while one is already attached is refused
(``503``) rather than silently multiplexed: ``play()`` has exactly one peer
to address, and multiplexing playback to N tabs is a feature nobody asked
this task to build. This is a v1 engineering scope choice, not the "one
active ear at a time" daemon policy :mod:`embodiment.audio.endpoint`
describes (that policy is about which *endpoint* is attached; this is about
how many sockets one endpoint instance accepts).

"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
from typing import Any

from embodiment.audio.endpoint import EndpointDegradation
from embodiment.audio.remote.common import AUTH_EVENT_TYPE, DEGRADED_UNAUTHORIZED, _new_id
from embodiment.realtime import wire


class _RemoteAuth:
    """Auth gate, connection handler and inbound frames (mixin of :class:`RemoteEndpoint`)."""

    # -- one connection's lifetime ---------------------------------------

    async def _authenticate(self, connection: Any) -> bool:
        """Read exactly one ``{"type": "auth", "secret": ...}`` message.

        Never raises. ``True`` only when the secret matched
        (constant-time); every other outcome — timeout, malformed JSON, the
        wrong ``type``, a missing/wrong secret, the peer vanishing mid-read —
        closes the socket with WebSocket close code 1008 and records exactly
        one :data:`DEGRADED_UNAUTHORIZED`, whose reason is always a static
        phrase (wave 1 lesson 5: never the value the peer supplied).
        """
        try:
            raw = await asyncio.wait_for(connection.recv(), timeout=self.config.auth_deadline)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            await self._refuse_unauthenticated(connection, "no auth message inside the deadline")
            return False
        except Exception:  # noqa: BLE001  # the peer vanished before authenticating
            await self._refuse_unauthenticated(connection, "connection ended before authenticating")
            return False

        try:
            text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
            payload = json.loads(text)
        except Exception:  # noqa: BLE001  # not this client's job to parse garbage
            await self._refuse_unauthenticated(connection, "first message was not valid JSON")
            return False
        if not isinstance(payload, dict) or payload.get("type") != AUTH_EVENT_TYPE:
            await self._refuse_unauthenticated(connection, "first message was not an auth event")
            return False

        supplied = payload.get("secret")
        if not isinstance(supplied, str) or not supplied or not self._secret_matches(supplied):
            await self._refuse_unauthenticated(connection, "auth secret missing or did not match")
            return False
        return True

    def _secret_matches(self, supplied: str) -> bool:
        """Constant-time compare. Never raises: ``hmac.compare_digest(str, str)``
        rejects any non-ASCII character with a ``TypeError`` (found by round 2's
        own bidi/control-character attack), so both sides compare as bytes
        instead — bytes comparison has no such restriction, for any input."""
        try:
            return hmac.compare_digest(
                supplied.encode("utf-8", "surrogatepass"),
                self.config.secret.encode("utf-8", "surrogatepass"),
            )
        except Exception:  # noqa: BLE001  # an unencodable secret is simply not a match
            return False

    async def _refuse_unauthenticated(self, connection: Any, reason: str) -> None:
        with self._lock:
            self._unauthorized_count += 1
        self._degradation = EndpointDegradation(DEGRADED_UNAUTHORIZED, reason)
        try:
            await connection.close(code=1008, reason="unauthorized")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  # the peer is already gone; nothing to report to it
            with self._lock:
                self._send_errors += 1

    async def _handle_connection(self, connection: Any) -> None:
        # The handler is running: this handshake definitely reached OPEN, so
        # the claim is no longer eligible for the staleness backstop above —
        # only THIS handler's own `finally` releases it from here on, no
        # matter how long authentication or the session itself take (round 4
        # finding 1; keeps round 2's "refused even mid-auth" guarantee).
        with self._lock:
            if self._pending_connection is connection:
                self._connection_pending_since = None
        self._session_id = _new_id("sess")
        self._response_id = _new_id("resp")
        try:
            if not await self._authenticate(connection):
                return

            with self._lock:
                self._connection = connection
                self._connected = True
            try:
                await connection.send(self._session_created_json())
            except Exception:  # noqa: BLE001  # the peer vanished before it heard anything
                with self._lock:
                    self._send_errors += 1
            try:
                async for raw in connection:
                    self._on_client_message(raw)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001  # any transport fault just ends this connection
                with self._lock:
                    self._connection_drop_count += 1
        finally:
            with self._lock:
                self._connection_pending = False
                if self._pending_connection is connection:
                    self._pending_connection = None
                if self._connection is connection:
                    self._connection = None
                    self._connected = False
                    self._sent_tail.clear()  # a pause never replays to the next peer

    def _on_client_message(self, raw: Any) -> None:
        """Decode one browser-sent frame. Never raises; every fault is counted."""
        try:
            text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
            payload = json.loads(text)
        except Exception:  # noqa: BLE001  # a frame this client did not write
            with self._lock:
                self._frames_malformed += 1
            return
        if not isinstance(payload, dict):
            with self._lock:
                self._frames_malformed += 1
            return

        kind = payload.get("type")
        if kind == wire.APPEND_EVENT_TYPE:
            self._on_append(payload)
        elif kind == wire.SESSION_UPDATE_EVENT_TYPE:
            with self._lock:
                self._session_updates_received += 1
            self._enqueue_control(self._session_updated_json(payload))
        else:
            with self._lock:
                self._unknown_frames += 1

    def _on_append(self, payload: dict[str, Any]) -> None:
        audio_b64 = payload.get("audio")
        if not isinstance(audio_b64, str):
            with self._lock:
                self._frames_malformed += 1
            return
        try:
            frame = base64.b64decode(audio_b64, validate=False)
        except Exception:  # noqa: BLE001  # malformed base64 from the peer
            with self._lock:
                self._frames_malformed += 1
            return

        with self._lock:
            self._frames_received += 1
            muted = self._muted
            callback = self._on_frame if self._capturing else None
        if muted:
            with self._lock:
                self._frames_muted_dropped += 1
            return
        if callback is None:
            return
        try:
            callback(frame)
        except Exception:  # noqa: BLE001  # a caller's callback must never kill this reader
            with self._lock:
                self._callback_errors += 1
