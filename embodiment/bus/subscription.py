"""embodiment.bus.subscription — the bounded drop policy and the per-consumer
:class:`Subscription` queue of :mod:`embodiment.bus` (split out of it;
``embodiment.bus`` re-exports every name here).

Round 2, defect 5 — the lifetime drop counters (and the shared drop policy of defect 2)
-----------------------------------------------------------------------------------------
5. **Transcripts could be dropped with ``drops`` still reading zero.**
   :class:`Subscription`'s single ``_drops`` counter conflated two different
   things: the PENDING count that rides onto the next delivered event's
   ``gap`` field (and resets once reported) and a lifetime total a host would
   read via ``.drops``. Reading ``.drops`` after fully draining a subscription
   always saw the just-reset pending count — 0 — even though real drops had
   happened. Fixed: a separate lifetime :attr:`Subscription.drops` (never
   resets) and :attr:`Subscription.drops_by_kind`. Separately: the fallback
   policy (evict the oldest event of ANY kind when no ``features`` event is
   queued to sacrifice) can still evict a ``transcript``/``degradation`` — an
   unbounded queue would be worse — but it is no longer silent:
   :attr:`Subscription.protected_drops` counts it, and :class:`Bus` records ONE
   bounded, counted :data:`DEGRADED_PROTECTED_DROP` (via the same bounded
   ledger from defect 4) naming that a protected kind was sacrificed.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import replace
from typing import Iterable, Optional

from embodiment.bus.common import _DROP_FIRST_KINDS
from embodiment.bus.schema import Event


def _drop_policy(
    queue: "deque[Event]", maxsize: int, incoming_kind: str
) -> tuple[bool, Optional[str], bool]:
    """The ONE bounded-queue eviction policy shared by :class:`Subscription` and
    :class:`Bus`'s broker fan-out queue (round 2, defect 2 — lesson 8: one code
    path instead of two queues quietly drifting apart).

    Returns ``(accept, dropped_kind, protected)``:

    - ``accept`` — ``True`` if *incoming* should be appended to *queue* (the
      caller still does the actual ``append``; this function only decides and,
      when eviction is needed, mutates *queue* to make room).
    - ``dropped_kind`` — the ``kind`` of the event actually dropped by THIS
      call, or ``None`` if nothing was (queue had room).
    - ``protected`` — ``True`` when the dropped event was NOT a
      :data:`_DROP_FIRST_KINDS` member — i.e. a ``transcript``/``degradation``/
      etc. had to be sacrificed as a LAST RESORT because no ``features`` event
      was queued to evict instead.

    Policy: an incoming drop-first-kind event arriving at capacity is dropped
    OUTRIGHT (never evicts anything — ``accept=False``). Anything else
    arriving at capacity first evicts the OLDEST queued drop-first-kind event
    (freeing room without ever touching a protected kind); only when no
    drop-first event is queued at all does it fall back to evicting the oldest
    event of ANY kind, so the queue still cannot grow unbounded — this is the
    "last resort, never SILENTLY" path (round 2, defect 5).
    """
    if len(queue) < maxsize:
        return True, None, False
    if incoming_kind in _DROP_FIRST_KINDS:
        return False, incoming_kind, False
    for index, queued in enumerate(queue):
        if queued.kind in _DROP_FIRST_KINDS:
            evicted = queue[index]
            del queue[index]
            return True, evicted.kind, False
    evicted = queue[0]
    queue.popleft()
    return True, evicted.kind, True


class Subscription:
    """A bounded, thread-safe per-consumer queue an SSE handler (task t16) drains.

    Never grows unbounded: once ``maxsize`` events are queued, further
    delivery drops the OLDEST event still eligible to be dropped rather than
    blocking the publisher or growing memory, via :func:`_drop_policy`.
    ``features`` events are dropped FIRST — see the module docstring — so a
    slow dashboard loses live waveform frames long before it loses a spoken
    turn or a degradation record. Every drop is counted PENDING (rides onto
    the ``gap`` field of the next event this subscription actually delivers,
    then resets) AND cumulatively (:attr:`drops`, :attr:`drops_by_kind`,
    :attr:`protected_drops` — round 2, defect 5: these never reset, so
    draining a subscription and then reading ``.drops`` still reports the
    true lifetime total rather than the just-reset pending count).
    """

    __slots__ = (
        "_kinds",
        "_maxsize",
        "_cv",
        "_queue",
        "_pending_drops",
        "_lifetime_drops",
        "_drops_by_kind",
        "_protected_drops",
        "_closed",
    )

    def __init__(self, *, kinds: Optional[Iterable[str]] = None, maxsize: int) -> None:
        self._kinds = frozenset(kinds) if kinds is not None else None
        self._maxsize = max(1, int(maxsize))
        self._cv = threading.Condition()
        self._queue: deque[Event] = deque()
        self._pending_drops = 0
        self._lifetime_drops = 0
        self._drops_by_kind: dict[str, int] = {}
        self._protected_drops = 0
        self._closed = False

    @property
    def kinds(self) -> Optional[frozenset[str]]:
        return self._kinds

    def qsize(self) -> int:
        with self._cv:
            return len(self._queue)

    @property
    def drops(self) -> int:
        """Lifetime total events dropped from this subscription. Never resets."""
        with self._cv:
            return self._lifetime_drops

    @property
    def drops_by_kind(self) -> dict[str, int]:
        """Lifetime drops broken down by the KIND of event that was dropped."""
        with self._cv:
            return dict(self._drops_by_kind)

    @property
    def protected_drops(self) -> int:
        """Lifetime count of drops that sacrificed a NON-``features`` event
        (round 2, defect 5's "never silently" case)."""
        with self._cv:
            return self._protected_drops

    def _record_drop_locked(self, dropped_kind: str, *, protected: bool) -> None:
        """Call with ``self._cv``'s lock already held."""
        self._pending_drops += 1
        self._lifetime_drops += 1
        self._drops_by_kind[dropped_kind] = self._drops_by_kind.get(dropped_kind, 0) + 1
        if protected:
            self._protected_drops += 1

    def _offer(self, event: Event) -> Optional[str]:
        """Called by :class:`Bus`, with ``Bus._lock`` already held, for every
        published event. Never raises. Returns the KIND of a protected event
        this call had to evict (round 2, defect 5), or ``None``.
        """
        if self._kinds is not None and event.kind not in self._kinds:
            return None
        with self._cv:
            if self._closed:
                return None
            accept, dropped_kind, protected = _drop_policy(self._queue, self._maxsize, event.kind)
            if dropped_kind is not None:
                self._record_drop_locked(dropped_kind, protected=protected)
            if accept:
                self._queue.append(event)
                self._cv.notify()
        return dropped_kind if protected else None

    def get(self, timeout: Optional[float] = None) -> Optional[Event]:
        """Block up to *timeout* seconds (``None`` = forever) for the next event.

        Returns ``None`` on timeout or once :meth:`close` has been called and
        the queue has drained. A returned event carries ``gap`` > 0 when one
        or more events were dropped from this subscription since its last
        delivery.
        """
        with self._cv:
            deadline = None if timeout is None else time.monotonic() + timeout
            while not self._queue and not self._closed:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._cv.wait(timeout=remaining)
            if not self._queue:
                return None
            event = self._queue.popleft()
            gap, self._pending_drops = self._pending_drops, 0
            if gap:
                event = replace(event, gap=gap)
            return event

    def drain(self) -> list[Event]:
        """Return every currently-queued event without blocking, resetting the
        PENDING (not lifetime) drop counter."""
        out: list[Event] = []
        while True:
            event = self.get(timeout=0.0)
            if event is None:
                return out
            out.append(event)

    def close(self) -> None:
        """Idempotent; wakes any blocked :meth:`get` with ``None``. Never raises."""
        with self._cv:
            self._closed = True
            self._cv.notify_all()
