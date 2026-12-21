"""The realtime ears: one lobes ``/v1/realtime`` session, and never an exception.

What this is
------------
:class:`RealtimeEars` discovers a lobes gateway's session lane, dials it,
streams captured PCM16 to it, and hands back the typed events
:mod:`embodiment.realtime.wire` decodes. It is the **perception seam** of the
presence loop: audio in, turn boundaries and transcripts out. It never speaks,
never decides, and never raises into the daemon that owns it.

Ears only
---------
The session is transcription-only by construction. This module has no encoder
for the two client events that arm a server-side reply, and contains no string
naming either of them — ``tests/test_realtime_wire.py::TestEarsOnly`` parses
this file and fails on the literals. The daemon takes the transcript, recalls,
calls its own model and speaks through the batch speech route; the socket is a
listening ear, never a second voice. Barge-in is the daemon's too: on a speech
onset during playback it stops its own speaker.

Never raises, always records
----------------------------
Every public method returns a value. Each distinct fault produces **exactly
one** :class:`RealtimeDegradation` naming that fault — an absent advert is not
a handshake failure, a refused upgrade is not a dead port, a mid-session drop
is not a malformed frame — and leaves the caller running. Repeating faults
(a stalled queue dropping its two-hundredth frame, audio pushed into a dead
socket) record once per session, because a record that arrives thirty times a
second is a log, not a signal. The counters keep counting; only the record is
once.

There is deliberately **no reconnect loop** here. :attr:`connected` and
:attr:`degraded` say where the session stands and the caller decides what to
do about it — a lifecycle that retries belongs above this seam, where it can
see whether retrying is still the right thing.

The rest of the design record lives with the code it describes: the waits and
the liveness clock in :mod:`embodiment.realtime.client_codes` and
:mod:`embodiment.realtime.client_values`, the secret and the two sanitisers in
:mod:`embodiment.realtime.client_safe`, backpressure in
:mod:`embodiment.realtime.client_io` and the lazy transport import in
:mod:`embodiment.realtime.client_connect`. This module is the facade: it
re-exports every name that used to live here, and :class:`RealtimeEars` is
assembled from the mixins of those modules.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Any, Optional

__all__ = [
    "RealtimeConfig",
    "RealtimeDegradation",
    "RealtimeEars",
    "CloseReport",
    "REDACTED",
    "ADVERT_ABSENT",
    "AUDIO_DROPPED",
    "AUDIO_NOT_BYTES",
    "AUDIO_NOT_CONFIGURED",
    "CLOSE_INCOMPLETE",
    "DISCOVERY_FAILED",
    "DISCOVERY_MALFORMED",
    "FRAME_MALFORMED",
    "HANDSHAKE_FAILED",
    "HANDSHAKE_TIMEOUT",
    "MAX_DEGRADATIONS",
    "NOT_CONNECTED",
    "ROLE_INFEASIBLE",
    "SERVER_ERROR",
    "SESSION_DROPPED",
    "TRANSPORT_MISSING",
    "UNAUTHORIZED",
    "UPGRADE_REQUIRED",
]

from embodiment.realtime.client_codes import (  # noqa: F401
    _DEFAULT_GATEWAY,
    _ENV_KEY,
    _ENV_KEY_FALLBACK,
    _ENV_URL,
    _MAX_REASON_LEN,
    _QUEUE_SECONDS,
    ADVERT_ABSENT,
    AUDIO_DROPPED,
    AUDIO_NOT_BYTES,
    AUDIO_NOT_CONFIGURED,
    CLOSE_INCOMPLETE,
    DEFAULT_CLOSE_HANDSHAKE_TIMEOUT,
    DEFAULT_MAX_QUEUE_BYTES,
    DEFAULT_PING_INTERVAL,
    DEFAULT_PING_TIMEOUT,
    DEFAULT_POLL_INTERVAL,
    DISCOVERY_FAILED,
    DISCOVERY_MALFORMED,
    FRAME_MALFORMED,
    HANDSHAKE_FAILED,
    HANDSHAKE_TIMEOUT,
    MAX_DEGRADATIONS,
    NOT_CONNECTED,
    REDACTED,
    ROLE_INFEASIBLE,
    SERVER_ERROR,
    SESSION_DROPPED,
    TRANSPORT_MISSING,
    UNAUTHORIZED,
    UPGRADE_REQUIRED,
)
from embodiment.realtime.client_connect import (  # noqa: F401
    _RealtimeConnect,
)
from embodiment.realtime.client_io import (  # noqa: F401
    _RealtimeIO,
    _swallow,
)
from embodiment.realtime.client_safe import (  # noqa: F401
    _as_json_object,
    _error_code,
    _error_message,
    _peer_origin,
    _safe,
)
from embodiment.realtime.client_status import (  # noqa: F401
    _RealtimeStatus,
)
from embodiment.realtime.client_values import (  # noqa: F401
    CloseReport,
    RealtimeConfig,
    RealtimeDegradation,
)

# ── the ears ─────────────────────────────────────────────────────────────────


class RealtimeEars(_RealtimeStatus, _RealtimeConnect, _RealtimeIO):
    """One ears-only realtime session.

    Lifecycle: :meth:`connect`, then :meth:`send_audio` from wherever capture
    runs and :meth:`events` from wherever the loop runs, then :meth:`close`.
    Every one of them is safe to call at any point in that sequence, including
    out of order — a daemon's shutdown path must not depend on how far the
    startup path got.
    """

    def __init__(
        self,
        config: Optional[RealtimeConfig] = None,
        *,
        on_degrade: Any = None,
    ) -> None:
        self.config = config or RealtimeConfig()
        self._on_degrade = on_degrade
        # Review finding 15 (PR #87): bounded, with the evictions counted —
        # a record the ledger could not keep is still a number a host sees.
        self._degradations: deque[RealtimeDegradation] = deque(maxlen=MAX_DEGRADATIONS)
        self._degradations_evicted = 0
        self._server_errors = 0
        self._recorded_once: set[str] = set()
        self._lock = threading.Lock()
        self._queue: deque[bytes] = deque()
        self._queued_bytes = 0
        self._dropped_frames = 0
        self._dropped_bytes = 0
        self._ws: Any = None
        self._writer: Optional[asyncio.Task[None]] = None
        self._connected = False
        self._lost = False
        self._closing = False
        self._closed = False
        self._session_id = ""
        self._last_event_at: Optional[float] = None
