"""embodiment.bus.broker — the broker fan-out methods of
:class:`embodiment.bus.Bus`, as a mixin (split out of it; ``Bus`` inherits it, so
every method keeps its name and behaviour).

Round 2, defect 2 — a slow broker blocked the publisher
--------------------------------------------------------
2. **A slow broker blocked the publisher.** ``publish()`` used to call the
   broker client synchronously, so a hot ``features`` publish (~30-60/s from
   the audio path) blocked on however long the broker took. Fixed: broker
   fan-out now goes through a bounded queue (:data:`DEFAULT_BROKER_QUEUE_SIZE`)
   drained by ONE lazily-started daemon worker thread
   (:meth:`Bus._broker_worker`), using the SAME drop-oldest-``features``-first
   policy as a subscriber (:func:`_drop_policy`, factored out so both queues
   share one implementation — lesson 8). In-process delivery stays fully
   synchronous inside :meth:`publish` — only the network hop moved off the
   caller's thread.

Round 3, defect 1 — ``close()`` never actually disabled the broker
-------------------------------------------------------------------
1. **``close()`` never actually disabled the broker.** The round-2 worker
   loop only checked ``_broker_stop`` when its queue was EMPTY
   (``while not queue and not stop: wait()``) — a non-empty queue skipped
   that check entirely and kept draining, ignoring a concurrent ``close()``
   for as long as the backlog took to send. Worse, ``close()`` cleared
   ``self._broker_client`` to ``None`` unconditionally while the worker could
   still be mid-drain, so the worker's very next ``_ensure_broker_client()``
   call rebuilt a SECOND client via ``client_factory`` and kept publishing
   through it — measured: 6 queued events against a 0.5s-per-call client,
   ``close(deadline=0.3)`` reported ``unsent=4``, yet all 6 had reached the
   broker 3.5s later through a rebuilt client the report never mentioned.
   Fixed: :attr:`Bus._closed` (a :class:`threading.Event`, distinct from the
   temporary, retry-eligible ``_broker_disabled``) is set FIRST in
   :meth:`close`, before anything else, and is honoured at the top of
   :meth:`_publish_broker_sync`, :meth:`_ensure_broker_core`,
   :meth:`_ensure_broker_client` AND :meth:`tick` — a closed bus builds no
   client, ever, after ``close()`` was called. The worker loop now checks
   ``_broker_stop`` BEFORE looking at the queue, every iteration, so a
   non-empty queue no longer masks a pending stop. The one event already
   mid-flight when ``close()`` runs may still complete (an in-progress
   blocking network call cannot be aborted from outside), but nothing past it
   ever gets dequeued — making :attr:`BusCloseReport.broker_events_unsent`
   genuinely true, not a snapshot a moment before more sending happened.
"""

from __future__ import annotations

import threading

from embodiment.bus.common import (
    DEGRADED_BROKER_RECOVERED,
    DEGRADED_BROKER_UNAVAILABLE,
    LOCAL_ONLY_KINDS,
    _reason_or_generic,
)
from embodiment.bus.schema import Event
from embodiment.bus.subscription import _drop_policy
from embodiment.safe_reason import describe_exception


class _BusBroker:
    """The queue, the worker thread, the publish and the bounded retry."""

    # ── internals: MQTT fan-out (round 2: async, off the caller's thread) ──

    def _enqueue_broker(self, event: Event) -> None:
        if event.kind in LOCAL_ONLY_KINDS:
            return
        with self._broker_lock:
            disabled = self._broker_disabled
        if disabled:
            return
        accept = False
        with self._broker_cv:
            accept, dropped_kind, _protected = _drop_policy(
                self._broker_queue, self._broker_queue_maxsize, event.kind
            )
            if dropped_kind is not None:
                self.broker_events_dropped += 1
            if accept:
                self._broker_queue.append(event)
                self._broker_cv.notify()
        if accept:
            self._ensure_broker_thread()

    def _ensure_broker_thread(self) -> None:
        with self._broker_cv:
            if self._broker_thread is not None and self._broker_thread.is_alive():
                return
            if self._broker_stop.is_set():
                return
            self._broker_thread = threading.Thread(
                target=self._broker_worker, name="embodiment-bus-broker", daemon=True
            )
            self._broker_thread.start()

    def _broker_worker(self) -> None:
        """Drains :attr:`_broker_queue`, one event at a time, off the caller's
        thread (round 2, defect 2).

        Round 3, defect 1: ``_broker_stop`` is checked FIRST, every
        iteration, REGARDLESS of whether the queue is empty. The round-2
        version only checked it inside the empty-queue wait loop, so a
        non-empty queue masked a pending stop entirely and the worker kept
        draining a full backlog after ``close()`` had already returned.
        Whatever remains queued the moment stop is observed is abandoned —
        never dequeued, never sent — which is what makes
        :attr:`BusCloseReport.broker_events_unsent` true rather than a
        snapshot. The one event already popped and mid-``_publish_broker_sync``
        when stop fires may still complete (an in-flight network call cannot
        be aborted from here), but nothing past it ever starts.
        """
        while True:
            with self._broker_cv:
                if self._broker_stop.is_set():
                    return
                while not self._broker_queue and not self._broker_stop.is_set():
                    self._broker_cv.wait(timeout=1.0)
                if self._broker_stop.is_set():
                    return
                if not self._broker_queue:
                    continue
                event = self._broker_queue.popleft()
            self._publish_broker_sync(event)

    def _publish_broker_sync(self, event: Event) -> None:
        """The actual network call. Runs ONLY on the broker worker thread."""
        if self._closed.is_set():
            # Round 3, defect 1: checked FIRST, before even a CACHED client is
            # used — a closed bus must never publish again, even through a
            # client built before close() ran.
            return
        with self._broker_lock:
            if self._broker_disabled:
                return
        if not self._ensure_broker_core():
            return
        client = self._ensure_broker_client()
        if client is None:
            return
        with self._broker_lock:
            envelope_cls = self._envelope_cls
            type_to_topic = self._type_to_topic
        if envelope_cls is None or type_to_topic is None:
            return
        try:
            envelope = envelope_cls.new(
                type=f"embodiment.bus.{event.kind}",
                source=self._source,
                data=event.to_dict(),
                time=event.ts,
                id=f"evt-bus-{self._source}-{self._run_token}-{event.seq}",
            )
            topic = type_to_topic(envelope.type)
            result = client.publish_event(envelope, topic)
            if not bool(getattr(result, "ok", False)):
                # Round 2, defect 1: a broker's PublishResult.reason is
                # transport-controlled text we did not construct, and MUST NOT
                # be trusted verbatim — a hostile/buggy client can put whatever
                # it wants there, including an echo of the payload it choked
                # on. _reason_or_generic only surfaces it when restricting it
                # to a safe charset changes NOTHING (a real client's reason is
                # always a short slug like "no_conn"); anything that had to be
                # altered is dropped to a fixed, generic message instead of
                # partially leaked.
                reason = _reason_or_generic(getattr(result, "reason", None))
                self._degrade_broker(f"publish failed: {reason}")
        except Exception as exc:  # noqa: BLE001  # the worker thread must never crash
            self._degrade_broker(describe_exception(exc))

    def _degrade_broker_locked(self, reason: str) -> None:
        """Record :data:`DEGRADED_BROKER_UNAVAILABLE`. Call with
        ``self._broker_lock`` already held. Disabling is idempotent within one
        down-period: repeated calls while already disabled are no-ops, so a
        broker down for a whole run still costs a BOUNDED number of ledger
        entries (one distinct code, a growing count — see defect 4), never one
        unbounded record per event.
        """
        if self._broker_disabled:
            return
        self._broker_disabled = True
        self._degrade(DEGRADED_BROKER_UNAVAILABLE, reason)

    def _degrade_broker(self, reason: str) -> None:
        with self._broker_lock:
            self._degrade_broker_locked(reason)

    def _maybe_retry_broker(self, now: float) -> None:
        """Round 2, defect 6a: bounded retry, driven by the caller's *now*.

        At most one retry attempt per :data:`DEFAULT_BROKER_RETRY_INTERVAL_S`
        (or the constructor override) while the broker is disabled. A
        successful reconnect records :data:`DEGRADED_BROKER_RECOVERED` and
        re-enables fan-out; a failed one re-disables via the same
        :meth:`_degrade_broker_locked` path a normal publish failure uses, so
        it costs one more bounded ledger count, never a fresh unbounded record.
        """
        with self._broker_lock:
            if not self._broker_disabled:
                return
            if self._broker_next_retry_at is not None and now < self._broker_next_retry_at:
                return
            self._broker_next_retry_at = now + self._broker_retry_interval_s
            self._broker_disabled = False
            self._broker_client = None
            self._envelope_cls = None
            self._type_to_topic = None
        recovered = self._ensure_broker_core() and self._ensure_broker_client() is not None
        if recovered:
            self._degrade(DEGRADED_BROKER_RECOVERED, "broker reachable again")
