"""Device voice (owner decision d8, 2026-12-21): live voice through the page's own device.

Off unless :data:`ENV_DEVICE_VOICE` turns it on (the owner's rule: an upgrade never changes
how Gwen behaves, every new lane is off until the operator turns it on). Off, nothing is
bound: ``GET /api/ear`` answers the unknown-route 404 every other unknown ``/api/`` path
answers, the status keys the page reads stay ``False``/``None``, and the Live button opens
the room ear exactly as before.

On, the dashboard serves ``GET /api/ear`` with ``Upgrade: websocket``, behind the same guard
as every other route (Host, Origin, then the install secret or, on the public hostname, the
Access assertion). The route relays to a :class:`~embodiment.audio.remote.RemoteEndpoint`
bound to loopback on a port the system picks, which the daemon attaches as the one ear
(``attach_ear``, the existing handover). The endpoint wants ``{"type": "auth", "secret"}``
as its first message; that secret is made here, per connection, with :mod:`secrets`, and
only the relay ever sends it: it is never in a URL, a response, a log or status. The page
holds no install secret on the public hostname, so it never sends one on this route.

This module holds the switch, the route's name, the lease one relayed connection holds on
the ear, and the counters status shows. The mixin that opens and releases the lease is
:mod:`embodiment.daemon.app.dx.device_ear`; the relay is :mod:`embodiment.http.server.ear`.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable, Optional

from embodiment.http.server import ear as ear_module

ENV_DEVICE_VOICE = "EMBODIMENT_DEVICE_VOICE"
ON_WORDS = frozenset({"1", "true", "yes", "on"})
OFF_WORDS = frozenset({"0", "off", "false", "no"})
TURN_ON_WITH = f"{ENV_DEVICE_VOICE}=on"

#: The WebSocket route, same origin as the page (the tunnel forwards only the dashboard).
EAR_ROUTE = ear_module.EAR_ROUTE
#: The ear's name in ``status()["ear"]["active"]`` and in the ``mic`` event.
DEVICE_EAR_NAME = "device"

#: The refusals the lease's opener answers, with their HTTP status.
DEVICE_EAR_BUSY = "device-ear-busy"
DEVICE_EAR_REFUSED = "device-ear-refused"
DEVICE_EAR_UNAVAILABLE = "device-ear-unavailable"
REFUSAL_STATUS = {DEVICE_EAR_BUSY: 409, DEVICE_EAR_REFUSED: 409, DEVICE_EAR_UNAVAILABLE: 503}


def device_voice_switch(value: Optional[str]) -> bool:
    """:data:`ENV_DEVICE_VOICE` read as the switch: off unless it says on. Unknown is off."""
    return str(value or "").strip().lower() in ON_WORDS


def device_voice_switch_valid(value: Optional[str]) -> bool:
    """Whether the setting is unset or a word it knows; an invalid one reads as off."""
    word = str(value or "").strip().lower()
    return not word or word in ON_WORDS or word in OFF_WORDS


class DeviceEarLease:
    """One relayed connection's hold on the device ear: the port, the first message, release.

    The secret is kept on the object and never in its ``repr``. :meth:`close` is idempotent
    and never raises; it hands the lease back to the daemon, which detaches the ear only if
    this lease's endpoint is still the active one (a later handover is not undone).
    """

    def __init__(
        self, endpoint: Any, secret: str, release: Callable[["DeviceEarLease"], None]
    ) -> None:
        self.endpoint = endpoint
        self._secret = secret
        self._release = release
        self._lock = threading.Lock()
        self._closed = False
        self.frames_in = 0
        self.frames_out = 0

    @property
    def port(self) -> int:
        """The loopback port the endpoint really listens on."""
        return int(getattr(self.endpoint, "bound_port", 0) or 0)

    @property
    def closed(self) -> bool:
        return self._closed

    def auth_message(self) -> str:
        """The endpoint's first message. Only the relay sends it, only to loopback."""
        return json.dumps({"type": "auth", "secret": self._secret})

    def count_in(self) -> None:
        """One frame relayed from the device to the endpoint."""
        with self._lock:
            self.frames_in += 1

    def count_out(self) -> None:
        """One frame relayed from the endpoint to the device."""
        with self._lock:
            self.frames_out += 1

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._release(self)
        except Exception as exc:  # noqa: BLE001  # a release that fails must not raise out
            del exc

    def __repr__(self) -> str:
        return f"DeviceEarLease(port={self.port}, closed={self._closed})"


class DeviceEarCounters:
    """What ``status()["device_voice"]`` reports. Counters only: no secret, no address."""

    def __init__(self, enabled: bool, switch_valid: bool) -> None:
        self.enabled = bool(enabled)
        self.switch_valid = bool(switch_valid)
        self.lock = threading.Lock()
        self.lease: Optional[DeviceEarLease] = None
        #: Held from the busy check until the lease is recorded or refused.
        self.reserved = False
        self.opened = 0
        self.released = 0
        self.refused: dict[str, int] = {}
        self.frames_in = 0
        self.frames_out = 0

    def refuse(self, code: str) -> dict[str, Any]:
        """Count *code* and answer it the way the route expects."""
        with self.lock:
            self.refused[code] = self.refused.get(code, 0) + 1
        return {"ok": False, "code": code, "http_status": REFUSAL_STATUS.get(code, 409)}

    def status(self) -> dict[str, Any]:
        with self.lock:
            lease = self.lease
            frames_in = self.frames_in + (lease.frames_in if lease is not None else 0)
            frames_out = self.frames_out + (lease.frames_out if lease is not None else 0)
            return {
                "enabled": self.enabled,
                "switch": ENV_DEVICE_VOICE,
                "switch_valid": self.switch_valid,
                "default": "off",
                "turn_on_with": TURN_ON_WITH,
                "route": EAR_ROUTE if self.enabled else None,
                "connected": lease is not None,
                "opened": self.opened,
                "released": self.released,
                "refused_by_code": dict(self.refused),
                "frames_in": frames_in,
                "frames_out": frames_out,
            }
