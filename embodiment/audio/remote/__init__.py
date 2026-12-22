"""The browser ear: a ``websockets`` server implementing ``AudioEndpoint`` (plan task ``t14``).

:class:`RemoteEndpoint` is the inbound half of the lobes ``/v1/realtime`` wire:
where :mod:`embodiment.realtime.client` DIALS a lobes gateway as a client, this
module LISTENS as a server, so a browser tab (or, later, a robot relay
speaking the same wire) can be Gwen's ears and mouth. It satisfies the same
:class:`~embodiment.audio.endpoint.AudioEndpoint` protocol
:mod:`embodiment.audio.host` does, so the daemon composing endpoints can swap
one for the other without touching anything above this seam. It also
duck-types the protocol's read-only ``sample_rate`` member added on
``realtime/t7`` (840b751), reporting a fixed 24000 — deliberately NOT merged
into this branch for that, since the protocol's own member test binds only
once both branches land on ``phase-b``.

v1 ships no robot support
--------------------------
Only a browser is an exercised, supported consumer today — see the new
section this task adds to ``README.md``. What ships is the *seam*
(``AudioEndpoint``, spoken over the lobes wire, inbound): a robot relay is a
future implementation of that same seam, arrived at by writing a new small
adapter, never a reason to touch the daemon that composes endpoints.

Never raises, never blocks, always records (C3 / wave 1 lessons 2, 3, 6)
----------------------------------------------------------------------------
Every public method is synchronous, non-blocking and never raises — the same
footing :mod:`embodiment.audio.endpoint` documents for every implementation.
:meth:`play` enqueues into a byte-bounded FIFO (:data:`_PLAYBACK_BUFFER_SECONDS`,
the same judgement call and rationale as ``host.py``'s) and refuses only the
NEW chunk on overflow, counted under :data:`DEGRADED_PLAYBACK_OVERFLOW`.
:meth:`stop_playback` cuts by clearing the queue and tracking the one chunk
genuinely in flight separately (mirroring ``host.py``'s
``_playback_active_remaining_bytes`` split), so at most one
:data:`_WRITE_SLICE_MS`-sized slice can still be crossing the wire after a
barge-in request. Mute is enforced in the one place a decoded frame can reach
a caller's callback — before it is ever handed to ``on_frame`` — never as a
filter applied afterwards.

Where the rest of the design record lives
-----------------------------------------
The server event JSON and why this module cannot reuse ``wire.py``'s codec are in
:mod:`embodiment.audio.remote.codec`; authentication (never the URL) and the
one-connection rule are in :mod:`embodiment.audio.remote.auth`; the one OS
thread running both directions is in :mod:`embodiment.audio.remote.server`.
This module is the facade: it re-exports every name that used to live here and
assembles :class:`RemoteEndpoint` from the mixins of those modules.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

from embodiment.audio.endpoint import EndpointCloseReport, EndpointDegradation, FrameCallback

__all__ = [
    "DEGRADED_TRANSPORT_MISSING",
    "DEGRADED_BIND_FAILED",
    "DEGRADED_START_TIMEOUT",
    "DEGRADED_NO_SECRET",
    "DEGRADED_UNAUTHORIZED",
    "DEGRADED_SECRET_IN_URL",
    "DEGRADED_PLAYBACK_OVERFLOW",
    "AUTH_EVENT_TYPE",
    "INTERRUPTED_EVENT_TYPE",
    "RemoteEndpointConfig",
    "RemoteEndpoint",
]

from embodiment.audio.remote.auth import (  # noqa: F401
    _RemoteAuth,
)
from embodiment.audio.remote.codec import (  # noqa: F401
    _RemoteCodec,
)
from embodiment.audio.remote.common import (  # noqa: F401
    _DEFAULT_AUTH_DEADLINE_S,
    _DEFAULT_DETACH_DEADLINE_S,
    _DEFAULT_HANDSHAKE_OPEN_TIMEOUT_S,
    _DEFAULT_START_DEADLINE_S,
    _MAX_INFLIGHT_CONTROL_SENDS,
    _NO_PEER_RETRY_S,
    _PENDING_CLAIM_MARGIN_S,
    _PLAYBACK_BUFFER_SECONDS,
    _PLAYBACK_LEAD_S,
    _REMOTE_SAMPLE_RATE_HZ,
    _SENDER_POLL_S,
    _SLICE_BYTES,
    _SLICE_SAMPLES,
    _WRITE_SLICE_MS,
    AUTH_EVENT_TYPE,
    DEGRADED_BIND_FAILED,
    DEGRADED_NO_SECRET,
    DEGRADED_PLAYBACK_OVERFLOW,
    DEGRADED_SECRET_IN_URL,
    DEGRADED_START_TIMEOUT,
    DEGRADED_TRANSPORT_MISSING,
    DEGRADED_UNAUTHORIZED,
    INTERRUPTED_EVENT_TYPE,
    SECRET_QUERY_PARAM,
    RemoteEndpointConfig,
    _new_id,
    _slices,
    _timestamp_ms,
)
from embodiment.audio.remote.pause import (  # noqa: F401
    _RemotePause,
)
from embodiment.audio.remote.playback import (  # noqa: F401
    _RemotePlayback,
)
from embodiment.audio.remote.server import (  # noqa: F401
    _RemoteServer,
)


class RemoteEndpoint(_RemoteServer, _RemoteAuth, _RemotePause, _RemotePlayback, _RemoteCodec):
    """The lobes ``/v1/realtime`` wire, served inbound, satisfying ``AudioEndpoint``.

    Args:
        secret: the install secret (or a per-endpoint secret) a connecting
            browser must present as ``?secret=...`` on the connect URL.
        host: interface to bind. Defaults to loopback — this endpoint is
            reached through whatever tunnel/reverse-proxy terminates TLS and
            enforces the operator's allow-list; loopback is not itself
            authentication (see ``CLAUDE.md``), which is exactly why
            ``secret`` is mandatory rather than optional.
        port: listening port. 8765 is an arbitrary default (a judgement call,
            unmeasured against any real deployment) meant to be overridden by
            whatever composes this endpoint.
        clock: zero-argument callable returning a monotonic float, used ONLY
            for the pending-claim staleness check (round 6). Defaults to
            :func:`time.monotonic`; tests inject a fake, manually-advanced
            clock so the staleness backstop's timing logic can be proven
            without any real sleeping — a real socket can still be aborted
            for real, while whether the resulting claim reads as "stale" is
            driven deterministically rather than by racing a wall clock
            against a loaded CI box.
    """

    def __init__(
        self,
        *,
        secret: str = "",
        host: str = "127.0.0.1",
        port: int = 8765,
        start_deadline: float = _DEFAULT_START_DEADLINE_S,
        auth_deadline: float = _DEFAULT_AUTH_DEADLINE_S,
        handshake_open_timeout: float = _DEFAULT_HANDSHAKE_OPEN_TIMEOUT_S,
        ping_interval: float = 20.0,
        ping_timeout: float = 20.0,
        close_handshake_timeout: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = RemoteEndpointConfig(
            secret=secret or "",
            host=host,
            port=port,
            start_deadline=start_deadline,
            auth_deadline=auth_deadline,
            handshake_open_timeout=handshake_open_timeout,
            ping_interval=ping_interval,
            ping_timeout=ping_timeout,
            close_handshake_timeout=close_handshake_timeout,
        )

        self._clock = clock
        self._lock = threading.Lock()
        self._attached = False
        self._closed = False
        self._capturing = False
        self._muted = False
        self._on_frame: FrameCallback | None = None

        self._thread: threading.Thread | None = None
        self._loop: Any = None
        self._stop_event: Any = None
        self._playback_wake: Any = None
        self._server: Any = None
        self._bound_port: int = port
        self._connection: Any = None
        self._connection_pending = False
        #: The exact connection object that currently holds the pending
        #: claim — round 4 finding 1's ownership guard, so a later
        #: connection's own handshake outcome can never release a DIFFERENT
        #: connection's still-legitimate claim.
        self._pending_connection: Any = None
        #: When the current claim was made, or ``None`` once a REAL running
        #: handler has confirmed it (see :meth:`_handle_connection`'s entry) —
        #: the staleness backstop only ever fires while this is set.
        self._connection_pending_since: float | None = None
        self._connected = False

        self._session_id = ""
        self._response_id = _new_id("resp")

        self._degradation: EndpointDegradation | None = None
        self._last_close_report: EndpointCloseReport | None = None

        self._playback_chunks: "deque[bytes]" = deque()
        self._playback_queued_bytes = 0
        self._playback_active_bytes = 0
        self._playback_sent_bytes = 0
        self._playback_stop_discarded_total = 0
        self._playback_overflow_count = 0
        self._playing = False
        #: Pacing (d8): when the peer will have sounded everything sent so far, on
        #: :attr:`_pace_clock` (real monotonic time, apart from the injectable ``clock``
        #: the pending-claim check uses); bumped stop generation; clear events sent.
        self._pace_clock: Callable[[], float] = time.monotonic
        self._playout_end = 0.0
        self._playback_generation = 0
        self._playback_clears_sent = 0
        self._init_pause()

        self._frames_received = 0
        self._frames_muted_dropped = 0
        self._frames_malformed = 0
        self._unknown_frames = 0
        self._session_updates_received = 0
        self._callback_errors = 0
        self._send_errors = 0
        self._connection_drop_count = 0
        self._unauthorized_count = 0
        self._rejected_busy_count = 0
        self._secret_in_url_count = 0
        self._path_parse_errors = 0
        self._handshake_aborted_count = 0
        self._server_thread_fault_count = 0
        self._control_sends_dropped = 0
        self._control_sends_inflight = 0
        self._bind_error: EndpointDegradation | None = None

    # -- lifecycle -----------------------------------------------------

    def attach(self) -> None:
        if self._attached:
            return
        self._closed = False
        self._bind_error = None
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            args=(ready,),
            name="embodiment-audio-remote",
            daemon=True,
        )
        self._thread.start()
        confirmed = ready.wait(timeout=max(0.0, self.config.start_deadline))
        if not confirmed:
            self._degradation = EndpointDegradation(
                DEGRADED_START_TIMEOUT, "server did not confirm listening in time"
            )
            return
        if self._bind_error is not None:  # NOSONAR - set by the server thread (_run)
            self._degradation = self._bind_error
            return
        if not self.config.secret:
            self._degradation = EndpointDegradation(
                DEGRADED_NO_SECRET, "no secret configured; every connection is refused"
            )
        self._attached = True

    def detach(self) -> None:
        self._shutdown(_DEFAULT_DETACH_DEADLINE_S)

    def close(self, deadline: float) -> EndpointCloseReport:
        return self._shutdown(deadline)

    # -- capture ---------------------------------------------------------

    def start_capture(self, on_frame: FrameCallback) -> None:
        self._on_frame = on_frame
        self._capturing = True

    def stop_capture(self) -> None:
        self._capturing = False

    @property
    def sample_rate(self) -> int:
        """The rate frames reach ``on_frame`` at: always :data:`_REMOTE_SAMPLE_RATE_HZ`.

        Duck-typed against the ``AudioEndpoint`` protocol's read-only
        ``sample_rate`` member (added on ``realtime/t7``, not merged into
        this branch — see the module docstring). Not measured: this endpoint
        never resamples, so the delivered rate is the declared wire rate by
        construction, the same way :class:`~embodiment.audio.endpoint.NullEndpoint`
        reports :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ` rather than
        a measurement of anything.
        """
        return _REMOTE_SAMPLE_RATE_HZ

    # -- mute ----------------------------------------------------------------

    def mute(self, muted: bool) -> None:
        self._muted = bool(muted)

    @property
    def muted(self) -> bool:
        return self._muted
