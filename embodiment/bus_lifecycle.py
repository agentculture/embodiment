"""embodiment.bus_lifecycle — the redaction, screening, subscription and tick
methods of :class:`embodiment.bus.Bus`, as a mixin (split out of it; ``Bus``
inherits it, so every method keeps its name and behaviour).

Round 2, defect 6b — speech is opt-in on a subscription
-------------------------------------------------------
   b. **``subscribe()`` defaulted to everything, including speech.** Fixed —
      see the privacy-boundary section above.

Round 2, defect 6a — the retry is driven by :meth:`tick`
---------------------------------------------------------
   a. **The broker degraded once and was never retried.** Fixed: bounded
      retry driven by :meth:`Bus.tick` (no clock of its own — see "no thread
      started here" below), at most once every
      :data:`DEFAULT_BROKER_RETRY_INTERVAL_S` seconds, recording
      :data:`DEGRADED_BROKER_RECOVERED` on success.

No thread started for the pure parts
-------------------------------------
Per the round-1 brief, the HEARTBEAT and RETRY decisions read no clock of
their own — both are driven by :meth:`Bus.tick`, which a host's own daemon
loop (or a test) calls with a wall-clock ``now`` it read itself, the same
"no clock inside the pure parts" discipline :mod:`embodiment.audio.features`
and :mod:`embodiment.presence` already use. Round 2 DOES add one background
thread — the broker worker — because defect 2 requires it: a network hop
cannot be made non-blocking without either a thread or an async runtime, and
this package has no async runtime. The worker is lazily started, owned
entirely by :class:`Bus`, and :meth:`Bus.close` stops it with a bounded join
that reports what it left unsent (lesson 6 — shutdown is a feature).
"""

from __future__ import annotations

from typing import Iterable, Optional

from embodiment.bus_common import (
    DEGRADED_OVERSIZE,
    DEGRADED_SCHEMA_INVALID,
    DEGRADED_SECRET_REDACTED,
    EVENT_KINDS,
    HEARTBEAT_INTERVAL_S,
    SPEECH_KINDS,
)
from embodiment.bus_schema import Event, _contains_secret
from embodiment.bus_subscription import Subscription
from embodiment.safe_reason import describe_exception


class _BusLifecycle:
    """``add_redact``, the publish-time screens, ``subscribe``/``unsubscribe`` and ``tick``."""

    def add_redact(self, *values: str) -> None:
        """Add secrets learned after start (a run token, D5 c75) to ``redact``: from now
        on an event carrying one is refused like one carrying the gateway key."""
        fresh = tuple(v for v in values if isinstance(v, str) and v)
        if not fresh:
            return
        with self._lock:
            self._redact = tuple(dict.fromkeys((*self._redact, *fresh)))

    def _screen_candidate(self, candidate: Event) -> Optional[tuple[str, str]]:
        """``(code, reason)`` refusing *candidate*, or ``None`` when it may go out.

        The three serialisation-time refusals, in the order they are checked:
        not JSON-serialisable, a redacted value present in the raw payload
        (see :func:`_contains_secret`), oversize. Runs under ``_lock`` and
        only reads; the caller records the degradation after release.
        """
        kind = candidate.kind
        try:
            serialised = candidate.to_json()
        except (TypeError, ValueError) as exc:
            return (
                DEGRADED_SCHEMA_INVALID,
                f"{kind}: not JSON-serialisable: {describe_exception(exc)}",
            )
        size = len(serialised.encode("utf-8"))
        if _contains_secret(candidate.data, self._redact):
            return DEGRADED_SECRET_REDACTED, f"{kind}: payload matched a redacted value"
        if size > self._max_event_bytes:
            return DEGRADED_OVERSIZE, f"{kind}: {size} bytes exceeds {self._max_event_bytes}"
        return None

    def _offer_to_subscribers_locked(self, event: Event) -> list[str]:
        """Deliver *event* to every live subscriber (caller holds ``_lock``).

        Returns the kinds of the PROTECTED events any subscriber's queue had to
        sacrifice to make room — one entry per drop — so the caller can record
        each as :data:`DEGRADED_PROTECTED_DROP` after the lock is released.
        """
        protected_kinds: list[str] = []
        for sub in self._subscribers:
            protected = sub._offer(event)  # noqa: SLF001  # one unit
            if protected is not None:
                protected_kinds.append(protected)
        return protected_kinds

    def subscribe(
        self,
        kinds: Optional[Iterable[str]] = None,
        *,
        include_speech: bool = False,
        maxsize: Optional[int] = None,
    ) -> Subscription:
        """Register and return a new :class:`Subscription`.

        Private by default (round 2, defect 6b, lesson 7): with ``kinds=None``
        (the default) the subscription receives every kind EXCEPT
        :data:`SPEECH_KINDS` (``transcript``/``reply``/``mesh``). Pass
        ``include_speech=True`` to receive everything, or name ``kinds=``
        explicitly — naming ``transcript``/``reply`` there is itself the
        deliberate ask, so an explicit ``kinds=`` is always honoured exactly
        (``include_speech`` is only consulted when ``kinds`` is omitted).
        """
        if kinds is None:
            resolved: Optional[Iterable[str]] = (
                None if include_speech else (EVENT_KINDS - SPEECH_KINDS)
            )
        else:
            resolved = kinds
        sub = Subscription(kinds=resolved, maxsize=maxsize or self._subscriber_queue_size)
        with self._lock:
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, subscription: Subscription) -> None:
        """Stop delivering to *subscription* and close it. Idempotent; never raises."""
        with self._lock:
            try:
                self._subscribers.remove(subscription)
            except ValueError:
                pass
        subscription.close()

    # ── public: heartbeat + broker retry + shutdown ─────────────────────────

    def tick(self, now: float) -> Optional[Event]:
        """Externally-driven heartbeat AND broker-retry check. Reads no clock
        of its own — both decisions are driven entirely by the *now* the
        caller supplies (see the module docstring's "no thread started for
        the pure parts" section).

        Emits a ``heartbeat`` event at most once per :data:`HEARTBEAT_INTERVAL_S`.
        Independently, when the broker is currently disabled, attempts a
        bounded reconnect at most once per :data:`DEFAULT_BROKER_RETRY_INTERVAL_S`
        (round 2, defect 6a) and records :data:`DEGRADED_BROKER_RECOVERED` on
        success. A no-op, returning ``None``, once :meth:`close` has been
        called (round 3, defect 1) — a closed bus neither emits nor retries.
        """
        if self._closed.is_set():
            return None
        self._maybe_retry_broker(now)
        with self._lock:
            due = (
                self._last_heartbeat is None or (now - self._last_heartbeat) >= HEARTBEAT_INTERVAL_S
            )
            if not due:
                return None
            self._last_heartbeat = now
        return self.publish("heartbeat", {})
