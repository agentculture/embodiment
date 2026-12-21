"""embodiment.bus_state — :meth:`embodiment.bus.Bus.__init__`, as the base class
:class:`_BusState` that ``Bus`` inherits (split out of it; the attributes keep
their names, and the :class:`~embodiment.bus.Bus` docstring documents the
arguments).

Round 2, defect 4 — the bounded degradation ledger these attributes hold
------------------------------------------------------------------------
4. **``degradations`` was unbounded.** 50,000 invalid publishes used to hold
   50,000 :class:`BusDegradation` records — a hostile or buggy publisher could
   exhaust the daemon's memory. Fixed: :attr:`Bus.degradations` now keeps only
   the FIRST occurrence per distinct CODE (capped at
   :data:`_MAX_DEGRADATION_CODES` distinct codes, itself far above this
   module's fixed vocabulary), :attr:`Bus.degradation_counts` tracks the total
   occurrences per code, and :attr:`Bus.degradations_dropped` counts anything
   that hit the distinct-code cap. A failing ``on_degrade`` hook is likewise
   counted (:attr:`Bus.hook_errors`) rather than silently swallowed — which
   also means that swallow is no longer "silent" in
   ``tests/test_no_silent_degradation.py``'s own terms, and its allow-list
   entry for ``Bus._degrade`` was removed accordingly.

Round 3, defect 3 — ``on_degrade`` fires once per new distinct code
--------------------------------------------------------------------
3. **``on_degrade`` fired per OCCURRENCE, not per new distinct code.** The
   docstring on :meth:`Bus.__init__`'s ``on_degrade`` parameter always said
   "whenever a NEW distinct code is first recorded"; the round-2
   implementation called the hook on every :meth:`_degrade` invocation
   regardless — measured: 1000 invalid publishes (one distinct code) meant
   1000 hook calls. Fixed to match the DOCSTRING's contract, not the code's:
   the hook now fires exactly once per distinct code, the moment it is FIRST
   recorded; :attr:`Bus.degradation_counts` already carries every subsequent
   occurrence, so nothing is lost, only de-duplicated at the hook boundary —
   the same reasoning :mod:`embodiment.daemon.state`'s own bounded ledger
   already applies to what it persists.
"""

from __future__ import annotations

import secrets
import threading
from collections import deque
from typing import Any, Callable, Iterable, Optional

from embodiment.bus_common import (
    DEFAULT_BROKER_QUEUE_SIZE,
    DEFAULT_BROKER_RETRY_INTERVAL_S,
    DEFAULT_MAX_EVENT_BYTES,
    DEFAULT_SOURCE,
    DEFAULT_SUBSCRIBER_QUEUE_SIZE,
    BusDegradation,
)
from embodiment.bus_schema import Event
from embodiment.bus_subscription import Subscription


class _BusState:
    """The constructor and every attribute it creates."""

    def __init__(
        self,
        *,
        source: str = DEFAULT_SOURCE,
        redact: Iterable[str] = (),
        max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
        subscriber_queue_size: int = DEFAULT_SUBSCRIBER_QUEUE_SIZE,
        broker_queue_size: int = DEFAULT_BROKER_QUEUE_SIZE,
        broker_retry_interval_s: float = DEFAULT_BROKER_RETRY_INTERVAL_S,
        host: Optional[str] = None,
        port: Optional[int] = None,
        client: Optional[Any] = None,
        client_factory: Optional[Callable[[], Any]] = None,
        on_degrade: Optional[Callable[[BusDegradation], None]] = None,
    ) -> None:
        self._source = source
        #: Fresh per Bus (so per daemon run): ``seq`` restarts at 1 with every run,
        #: and a consumer that keys events by id -- culture-rules stores one envelope
        #: per id and drops a repeat as a duplicate -- would otherwise discard a new
        #: run's events as copies of the last run's (found live, 2026-10-24, d7).
        self._run_token = secrets.token_hex(6)
        self._redact: tuple[str, ...] = tuple(s for s in redact if s)
        self._max_event_bytes = max(1, int(max_event_bytes))
        self._subscriber_queue_size = max(1, int(subscriber_queue_size))
        self._host = host
        self._port = port
        self._client = client
        self._client_factory = client_factory
        self._on_degrade = on_degrade

        self._lock = threading.Lock()
        self._seq = 0
        self._subscribers: list[Subscription] = []

        #: Set exactly once, first thing, by :meth:`close` (round 3, defect 1).
        #: Distinct from ``_broker_disabled``, which is a TEMPORARY,
        #: retry-eligible state ``tick()`` may clear again — ``_closed`` never
        #: clears. Honoured at the top of :meth:`publish`, :meth:`tick`,
        #: :meth:`_publish_broker_sync`, :meth:`_ensure_broker_core` and
        #: :meth:`_ensure_broker_client`: once set, no new client is ever
        #: built and no new work is ever accepted.
        self._closed = threading.Event()

        # ── bounded degradation ledger (round 2, defect 4) ──────────────────
        self.degradations: list[BusDegradation] = []
        self.degradation_counts: dict[str, int] = {}
        self.degradations_dropped = 0
        self.hook_errors = 0
        self._degradation_seen: set[str] = set()

        # ── broker fan-out: connection state, guarded by self._broker_lock ──
        self._broker_lock = threading.Lock()
        self._broker_disabled = False
        self._broker_client: Optional[Any] = None
        self._envelope_cls: Optional[Any] = None
        self._type_to_topic: Optional[Any] = None
        self._broker_retry_interval_s = max(0.0, float(broker_retry_interval_s))
        self._broker_next_retry_at: Optional[float] = None

        # ── broker fan-out: the queue + worker thread, guarded by _broker_cv ─
        self._broker_queue_maxsize = max(1, int(broker_queue_size))
        self._broker_cv = threading.Condition()
        self._broker_queue: deque[Event] = deque()
        self._broker_thread: Optional[threading.Thread] = None
        self._broker_stop = threading.Event()
        self.broker_events_dropped = 0

        self._last_heartbeat: Optional[float] = None
