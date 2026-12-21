"""The realtime ears' discovery and handshake.

Moved out of :mod:`embodiment.realtime.client` (which re-exports every name
here) to keep that module under the line cap; the sections below are the
parts of its design record that describe this code.


The transport import
--------------------
``websockets`` is an approved base dependency but is imported **lazily**, inside
the connect path, for two reasons that are the same reason: this module must be
importable, and its degradation vocabulary readable, on a host where the
transport is missing or broken — an ``ImportError`` at module scope would be an
exception into the daemon at import time, which is exactly what this module
exists not to do. The side effect is that ``tests/test_zero_deps.py``'s
measured runtime-import set stays green with no edit; that is a consequence of
the design, not its motive, and the two-line change that would let the import
move to module scope is named in this task's report.
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.request
from typing import Any, Mapping

from embodiment.realtime import wire
from embodiment.realtime.client.codes import (
    ADVERT_ABSENT,
    AUDIO_NOT_CONFIGURED,
    DISCOVERY_FAILED,
    DISCOVERY_MALFORMED,
    HANDSHAKE_FAILED,
    HANDSHAKE_TIMEOUT,
    ROLE_INFEASIBLE,
    TRANSPORT_MISSING,
    UNAUTHORIZED,
    UPGRADE_REQUIRED,
)
from embodiment.realtime.client.safe import (
    _as_json_object,
    _error_code,
    _error_message,
    _peer_origin,
)
from embodiment.safe_reason import describe_exception


class _RealtimeConnect:
    """Discovery and the handshake (mixin of :class:`RealtimeEars`)."""

    # -- discovery ---------------------------------------------------------

    def _fetch_capabilities(self) -> str:
        """Blocking, keyless ``GET /capabilities``. Runs off the event loop."""
        origin = self.config.gateway_url.rstrip("/")
        url = f"{origin}{wire.CAPABILITIES_PATH}"
        if not url.startswith(("http://", "https://")):
            raise ValueError("gateway_url must be http(s)")
        request = urllib.request.Request(url, method="GET")  # nosec B310 - scheme checked above
        with urllib.request.urlopen(  # nosec B310 - scheme checked above
            request, timeout=self.config.discovery_deadline
        ) as response:
            return response.read().decode("utf-8", "replace")

    async def _discover(self) -> bool:
        """True when this gateway advertises a usable session lane."""
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(self._fetch_capabilities),
                timeout=self.config.discovery_deadline,
            )
        except asyncio.TimeoutError:
            self._record(DISCOVERY_FAILED, "capabilities did not answer inside its deadline")
            return False
        except (OSError, ValueError) as exc:  # urllib.error.URLError is an OSError
            self._record(DISCOVERY_FAILED, describe_exception(exc))
            return False

        try:
            parsed = json.loads(body)
        except (ValueError, RecursionError):
            self._record(DISCOVERY_MALFORMED, "capabilities body did not parse as JSON")
            return False
        if not isinstance(parsed, dict):
            self._record(DISCOVERY_MALFORMED, "capabilities body was not an object")
            return False

        advert = parsed.get(wire.STT_ROLE)
        if not isinstance(advert, Mapping):
            self._record(ADVERT_ABSENT, f"no {wire.STT_ROLE!r} role in the capabilities advert")
            return False
        if not advert.get("feasible"):
            peer = _peer_origin(advert)
            self._record(
                ROLE_INFEASIBLE,
                f"{wire.STT_ROLE} is declared off on this gateway"
                + (f"; hosted_by {peer}" if peer else "; no peer referral"),
            )
            return False
        # A LIST, specifically. A string containing the token, or a mapping
        # keyed by it, would both satisfy ``in`` and neither is an advert — an
        # accidental match here dials a gateway that never claimed the lane.
        raw_responsibilities = advert.get("responsibilities")
        responsibilities = (
            tuple(raw_responsibilities) if isinstance(raw_responsibilities, (list, tuple)) else ()
        )
        if wire.REALTIME_RESPONSIBILITY not in responsibilities:
            self._record(
                ADVERT_ABSENT,
                f"{wire.STT_ROLE} does not advertise {wire.REALTIME_RESPONSIBILITY}",
            )
            return False
        return True

    # -- the handshake -----------------------------------------------------

    def _classify_refusal(self, status: int, body: Mapping[str, Any]) -> tuple[str, str]:
        message = _error_message(body)
        if status == 401 or status == 403:
            return UNAUTHORIZED, f"gateway refused the bearer key (HTTP {status})"
        if status == 426:
            return UPGRADE_REQUIRED, f"HTTP {status}: the route wanted a websocket upgrade"
        if status == 404 and _error_code(body) == "role_infeasible":
            peer = _peer_origin(body)
            return ROLE_INFEASIBLE, "HTTP 404 role_infeasible" + (
                f"; hosted_by {peer}" if peer else "; no peer referral"
            )
        if status == 404:
            return AUDIO_NOT_CONFIGURED, f"HTTP 404: {message or 'no audio surface here'}"
        return HANDSHAKE_FAILED, f"HTTP {status}: {message or 'handshake refused'}"

    async def connect(self) -> bool:
        """Discover, dial, and start the writer. ``False`` on any fault.

        Never raises. Exactly one degradation is recorded for whichever fault
        stopped it, and the caller keeps running either way.
        """
        if self._connected:
            return True
        self._closed = False
        self._closing = False
        if not await self._discover():
            return False

        try:
            from websockets.asyncio.client import connect as ws_connect
            from websockets.exceptions import InvalidStatus
        except ImportError as exc:  # pragma: no cover - an approved dependency
            self._record(TRANSPORT_MISSING, describe_exception(exc))
            return False

        origin = self.config.realtime_url or self.config.gateway_url
        url = wire.realtime_url(
            origin,
            input_sample_rate=self.config.input_sample_rate,
            aec_mode=self.config.aec_mode,
            language=self.config.language,
        )
        headers = {"Authorization": f"Bearer {self.config.api_key}"} if self.config.api_key else {}
        deadline = self.config.handshake_deadline
        try:
            self._ws = await asyncio.wait_for(
                ws_connect(
                    url,
                    additional_headers=headers,
                    open_timeout=deadline,
                    # The liveness clock, stated rather than inherited. Left to
                    # the transport's defaults this is 20 + 20 + 10 and a peer
                    # that vanishes without a FIN leaves the ear deaf for up to
                    # 50 s while `connected` stays True.
                    ping_interval=self.config.ping_interval,
                    ping_timeout=self.config.ping_timeout,
                    close_timeout=self.config.close_handshake_timeout,
                ),
                timeout=deadline,
            )
        except InvalidStatus as exc:
            status = getattr(getattr(exc, "response", None), "status_code", 0)
            body = _as_json_object(getattr(getattr(exc, "response", None), "body", b""))
            code, reason = self._classify_refusal(int(status or 0), body)
            self._record(code, reason)
            return False
        except (asyncio.TimeoutError, TimeoutError):
            self._record(HANDSHAKE_TIMEOUT, f"no handshake inside {deadline}s")
            return False
        except (OSError, ValueError) as exc:
            self._record(HANDSHAKE_FAILED, describe_exception(exc))
            return False
        except Exception as exc:  # noqa: BLE001  # a transport this client does not know
            # Recorded, never re-raised: an unfamiliar transport failure is
            # still a failure the host must see, and still not a traceback the
            # daemon should wear.
            self._record(HANDSHAKE_FAILED, describe_exception(exc))
            return False

        self._connected = True
        self._lost = False
        self._last_event_at = time.monotonic()
        self._writer = asyncio.get_running_loop().create_task(self._drain_forever())
        return True
