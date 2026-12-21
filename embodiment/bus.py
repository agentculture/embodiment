"""embodiment.bus — the internal event substrate: MQTT-through-events-cli,
projected in-process to bounded subscriber queues.

Plan task ``t13`` (spec target ``h16``), round 2 — five defects an independent
probe found in round 1 are fixed here (see the section headed "Round 2" below
for what changed and why). The operator's decision this module implements:
**MQTT (through events-cli) is the internal events substrate; the dashboard's
server-sent event stream (task ``t16``) is a PROJECTION of it; browsers never
touch MQTT.** :class:`Bus` therefore does two things on every
:meth:`Bus.publish` call, unconditionally: it offers the event to a broker
*when one answers*, and it hands the SAME event to every in-process
:class:`Subscription` *always*. A host with no broker reachable at all still
gets a fully working dashboard — the broker is a fan-out convenience for other
processes on the box, never a requirement for this process's own consumers.

Connection approach, reused rather than reinvented
--------------------------------------------------------
This module talks to the broker the same way :mod:`embodiment.events` does —
a lazy import of ``events_cli.core`` (pure-stdlib envelope/topic contract) and
``events_cli.client.EventClient`` (the paho-mqtt transport), degrade on
failure, never a raise. It keeps its OWN pair of lazy loaders
(:func:`_load_envelope_core`, :func:`_load_event_client_class`) rather than
importing :mod:`embodiment.events`'s private ones — see the round-1 rationale,
unchanged.

This module is the facade and holds :class:`Bus` itself; the rest of the original
module now lives beside it, with its part of this long design record moved to the
module whose code it describes. Every name is still importable from here.

- :mod:`embodiment.bus_common` — the constants, the degradation vocabulary
  (:data:`DEGRADED_BROKER_UNAVAILABLE` and the rest), :func:`fold_degradation`,
  the sanitiser, and the privacy boundary (``SPEECH_KINDS``).
- :mod:`embodiment.bus_schema` — :class:`Event`, the per-kind contract
  (``_REQUIRED_DATA_FIELDS``) and the validators ("One versioned schema").
- :mod:`embodiment.bus_subscription` — :class:`Subscription` and the shared drop
  policy (round 2, defect 5).
- :mod:`embodiment.bus_lifecycle` — ``add_redact``, the publish-time screens,
  ``subscribe``, ``unsubscribe`` and ``tick`` (round 2, defect 6; "No thread
  started for the pure parts").
- :mod:`embodiment.bus_broker` — the broker queue, worker and retry (round 2,
  defect 2; round 3, defect 1).

Round 2, defect 3 — delivery order (the code is :meth:`Bus.publish`)
--------------------------------------------------------------------
3. **Delivery could arrive out of ``seq`` order under concurrency.** ``seq``
   used to be assigned under the lock, then the lock released before
   in-process delivery — two threads could then deliver in the opposite order
   from the one their ``seq`` values imply. Fixed: seq assignment and
   in-process delivery are now ONE critical section (see :meth:`publish`); the
   lock is never held across the broker enqueue or an ``on_degrade`` call.

Round 3, defect 2 — publish after close (the code is :meth:`Bus.publish`)
----------------------------------------------------------------------
2. **``publish()`` after ``close()`` was silently accepted.** It returned a
   real :class:`Event`, burned a ``seq``, delivered to zero subscribers (they
   were already closed) and recorded nothing — C3 violated by omission.
   Fixed: :meth:`publish` checks :attr:`Bus._closed` FIRST, before validating
   anything or touching ``seq``, and refuses with one bounded, counted
   :data:`DEGRADED_PUBLISH_AFTER_CLOSE`.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from embodiment.bus_broker import _BusBroker
from embodiment.bus_common import (  # noqa: F401  # re-exported: the facade keeps every old name
    _DROP_FIRST_KINDS,
    _GENERIC_TRANSPORT_REASON,
    _MAX_REASON_LEN,
    _MAX_TOKEN_LEN,
    _SAFE_TOKEN_CHARS,
    _STRIP_CATEGORY,
    DEFAULT_BROKER_QUEUE_SIZE,
    DEFAULT_BROKER_RETRY_INTERVAL_S,
    DEFAULT_MAX_EVENT_BYTES,
    DEFAULT_SOURCE,
    DEFAULT_SUBSCRIBER_QUEUE_SIZE,
    DEGRADED_BROKER_RECOVERED,
    DEGRADED_BROKER_UNAVAILABLE,
    DEGRADED_OVERSIZE,
    DEGRADED_PROTECTED_DROP,
    DEGRADED_PUBLISH_AFTER_CLOSE,
    DEGRADED_SCHEMA_INVALID,
    DEGRADED_SECRET_REDACTED,
    EVENT_KINDS,
    HEARTBEAT_INTERVAL_S,
    LOCAL_ONLY_KINDS,
    SCHEMA_VERSION,
    SPEECH_KINDS,
    BusCloseReport,
    BusDegradation,
    _now_rfc3339,
    _reason_or_generic,
    _safe_token,
    _sanitize_reason,
    fold_degradation,
)
from embodiment.bus_lifecycle import _BusLifecycle
from embodiment.bus_schema import (  # noqa: F401  # re-exported: the facade keeps every old name
    _KIND_TYPE_CHECKS,
    _REQUIRED_DATA_FIELDS,
    ARRIVAL_LEVELS,
    MESH_EVENTS,
    RUN_STATES,
    Event,
    _check_arrival_types,
    _check_clients_types,
    _check_degradation_types,
    _check_features_types,
    _check_mesh_types,
    _check_mic_types,
    _check_reply_types,
    _check_run_types,
    _check_transcript_types,
    _contains_secret,
    _iter_strings,
    _nonempty_str,
    _plain_int,
    _validate_data,
)
from embodiment.bus_state import _BusState
from embodiment.bus_subscription import Subscription, _drop_policy  # noqa: F401
from embodiment.safe_reason import describe_exception

__all__ = [
    "SCHEMA_VERSION",
    "EVENT_KINDS",
    "MESH_EVENTS",
    "SPEECH_KINDS",
    "LOCAL_ONLY_KINDS",
    "HEARTBEAT_INTERVAL_S",
    "DEFAULT_MAX_EVENT_BYTES",
    "DEFAULT_SUBSCRIBER_QUEUE_SIZE",
    "DEFAULT_BROKER_QUEUE_SIZE",
    "DEFAULT_BROKER_RETRY_INTERVAL_S",
    "DEFAULT_SOURCE",
    "DEGRADED_BROKER_UNAVAILABLE",
    "DEGRADED_BROKER_RECOVERED",
    "DEGRADED_SCHEMA_INVALID",
    "DEGRADED_SECRET_REDACTED",
    "DEGRADED_OVERSIZE",
    "DEGRADED_PROTECTED_DROP",
    "DEGRADED_PUBLISH_AFTER_CLOSE",
    "BusDegradation",
    "BusCloseReport",
    "Event",
    "Subscription",
    "Bus",
    "fold_degradation",
]

#: How many DISTINCT degradation codes :class:`Bus` keeps a first-occurrence
#: record for (round 2, defect 4). A **judgement call**: this module's own
#: fixed vocabulary is 6 codes today; 64 is generous headroom for a future
#: addition while still bounding memory against a hostile/buggy caller that
#: somehow produces many distinct codes.
_MAX_DEGRADATION_CODES = 64


def _load_envelope_core() -> tuple[Any, Any, Any]:
    """Lazy import of events-cli's pure-stdlib envelope/topic core. See module docstring."""
    from events_cli.core import Envelope, now_rfc3339, type_to_topic

    return Envelope, type_to_topic, now_rfc3339


def _load_event_client_class() -> Any:
    """Lazy import of the real paho-mqtt-backed transport client."""
    from events_cli.client import EventClient

    return EventClient


class Bus(_BusState, _BusLifecycle, _BusBroker):
    """The internal event substrate. MQTT fan-out (when a broker answers) plus
    ALWAYS-on in-process delivery to every live :class:`Subscription`.

    Args:
        source: the CloudEvents ``source`` minted on every MQTT envelope, and
            the ``source`` on every :class:`Event`. Defaults to
            :data:`DEFAULT_SOURCE`.
        redact: literal secret values (the gateway key, the install secret,
            …). An event whose serialised JSON contains any of these is
            refused and recorded as :data:`DEGRADED_SECRET_REDACTED` — never
            sent to the broker or to any subscriber.
        max_event_bytes: see :data:`DEFAULT_MAX_EVENT_BYTES`.
        subscriber_queue_size: the default ``maxsize`` a new
            :meth:`subscribe` call uses when it does not override one.
        broker_queue_size: see :data:`DEFAULT_BROKER_QUEUE_SIZE`.
        broker_retry_interval_s: see :data:`DEFAULT_BROKER_RETRY_INTERVAL_S`.
        host, port: forwarded to a lazily-constructed real
            ``events_cli.client.EventClient``. Ignored when ``client`` or
            ``client_factory`` is supplied.
        client, client_factory: as :class:`embodiment.events.EventEmitter` —
            an injection seam for tests and advanced hosts.
        on_degrade: optional callback invoked whenever a NEW distinct
            :class:`BusDegradation` code is first recorded. Best-effort: an
            exception from it is counted (:attr:`hook_errors`), never
            propagated.
    """

    def publish(self, kind: str, data: Optional[dict[str, Any]] = None) -> Optional[Event]:
        """Validate, then deliver *data* as one ``kind`` event. Never raises (C3).

        Returns the delivered :class:`Event`, or ``None`` when the publish was
        refused — every refusal is recorded on :attr:`degradations` naming the
        reason, never silent.
        """
        if self._closed.is_set():
            # Round 3, defect 2: checked FIRST, before any validation or seq
            # assignment, so a publish after close() costs nothing — no seq
            # burned, no subscriber touched — and still records (C3).
            self._degrade(DEGRADED_PUBLISH_AFTER_CLOSE, "publish() called after close()")
            return None

        payload = dict(data) if isinstance(data, dict) else {}
        if kind == "degradation" and isinstance(payload.get("reason"), str):
            payload["reason"] = _sanitize_reason(payload["reason"])

        if kind not in EVENT_KINDS:
            self._degrade(DEGRADED_SCHEMA_INVALID, f"unknown kind: {_safe_token(kind)}")
            return None

        bad_field = _validate_data(kind, payload)
        if bad_field is not None:
            self._degrade(DEGRADED_SCHEMA_INVALID, f"{kind}: invalid or missing '{bad_field}'")
            return None

        # Round 2, defect 3: seq assignment and in-process delivery are ONE
        # critical section, so two publishing threads can never deliver out of
        # the order their seq values imply. A validation failure discovered
        # here just costs a harmless gap in the seq sequence (no event was
        # ever going to be delivered for it). The lock is never held across
        # _degrade/on_degrade or the broker enqueue — both happen below, after
        # release.
        protected_kinds: list[str] = []
        event: Optional[Event] = None
        with self._lock:
            self._seq += 1
            candidate = Event(
                v=SCHEMA_VERSION,
                kind=kind,
                ts=_now_rfc3339(),
                seq=self._seq,
                source=self._source,
                data=payload,
            )
            rejection = self._screen_candidate(candidate)
            if rejection is None:
                event = candidate
                protected_kinds = self._offer_to_subscribers_locked(event)

        if rejection is not None:
            self._degrade(*rejection)
            return None

        for protected_kind in protected_kinds:
            self._degrade(
                DEGRADED_PROTECTED_DROP,
                f"dropped a {_safe_token(protected_kind)} event under subscriber back-pressure",
            )

        assert event is not None  # nosec B101
        self._enqueue_broker(event)
        return event

    def close(self, deadline: float = 2.0) -> BusCloseReport:
        """Idempotent, never raises, returns within *deadline* seconds (lesson 6).

        Stops the broker worker thread with a bounded join and reports how
        many queued events it left unsent (round 2, defect 2; made TRUE in
        round 3, defect 1 — see the module docstring). ``self._closed`` is set
        FIRST, before anything else, so a publish/tick racing this call sees
        a closed bus rather than slipping in more work.
        """
        start = time.monotonic()
        self._closed.set()
        with self._lock:
            subs = list(self._subscribers)
            self._subscribers.clear()
        for sub in subs:
            sub.close()

        with self._broker_cv:
            self._broker_stop.set()
            self._broker_cv.notify_all()
        thread = self._broker_thread
        if thread is not None:
            remaining = max(0.0, deadline - (time.monotonic() - start))
            thread.join(timeout=remaining)
        worker_stopped = thread is None or not thread.is_alive()
        with self._broker_cv:
            unsent = len(self._broker_queue)

        closed_client = False
        with self._broker_lock:
            client = self._broker_client
            self._broker_client = None
        if client is not None:
            try:
                client.close()
                closed_client = True
            except Exception:  # nosec B110 # noqa: BLE001  # teardown must never raise
                pass
        elapsed = time.monotonic() - start
        return BusCloseReport(
            closed_broker_client=closed_client,
            subscribers_closed=len(subs),
            elapsed_s=elapsed,
            broker_worker_stopped=worker_stopped,
            broker_events_unsent=unsent,
        )

    # ── internals: the bounded degradation ledger (round 2, defect 4) ──────

    def _degrade(self, code: str, reason: str) -> None:
        """Record *code*/*reason* in the bounded ledger (defect 4). Round 3,
        defect 3: ``on_degrade`` fires exactly once per NEW distinct code —
        the moment it is first recorded — matching this class's own
        docstring, not once per occurrence. Every subsequent occurrence of
        the same code still increments :attr:`degradation_counts`; only the
        hook call is de-duplicated, the same way
        :mod:`embodiment.daemon.state`'s bounded ledger already treats a
        repeated code as one thing that happened N times rather than N
        separate things.
        """
        record = BusDegradation(code=code, reason=_sanitize_reason(reason))
        is_new = False
        with self._lock:
            self.degradation_counts[code] = self.degradation_counts.get(code, 0) + 1
            if code not in self._degradation_seen:
                if len(self._degradation_seen) >= _MAX_DEGRADATION_CODES:
                    self.degradations_dropped += 1
                else:
                    self._degradation_seen.add(code)
                    self.degradations.append(record)
                    is_new = True
        if is_new and self._on_degrade is not None:
            try:
                self._on_degrade(record)
            except Exception:  # noqa: BLE001  # a hook must never raise; count, don't swallow
                with self._lock:
                    self.hook_errors += 1

    def _ensure_broker_core(self) -> bool:
        if self._closed.is_set():  # round 3, defect 1
            return False
        with self._broker_lock:
            if self._envelope_cls is not None:
                return True
            if self._broker_disabled:
                return False
            try:
                envelope_cls, type_to_topic, _now = _load_envelope_core()
            except Exception as exc:  # noqa: BLE001  # degrade, never raise
                self._degrade_broker_locked(describe_exception(exc))
                return False
            self._envelope_cls = envelope_cls
            self._type_to_topic = type_to_topic
            return True

    def _ensure_broker_client(self) -> Optional[Any]:
        if self._closed.is_set():  # round 3, defect 1: never rebuild after close
            return None
        with self._broker_lock:
            if self._broker_client is not None:
                return self._broker_client
            if self._broker_disabled:
                return None
            try:
                if self._client is not None:
                    self._broker_client = self._client
                elif self._client_factory is not None:
                    self._broker_client = self._client_factory()
                else:
                    event_client_cls = _load_event_client_class()
                    self._broker_client = event_client_cls(host=self._host, port=self._port)
            except Exception as exc:  # noqa: BLE001  # degrade, never raise
                self._degrade_broker_locked(describe_exception(exc))
                return None
            return self._broker_client
