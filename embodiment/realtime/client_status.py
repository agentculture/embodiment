"""The realtime ears' state accessors, ``status`` and degradation recording.

Moved out of :mod:`embodiment.realtime.client` (which re-exports every name
here) to keep that module under the line cap; the sections below are the
parts of its design record that describe this code.


"""

from __future__ import annotations

import time
from typing import Any, Optional

from embodiment.realtime.client_codes import MAX_DEGRADATIONS
from embodiment.realtime.client_safe import _safe
from embodiment.realtime.client_values import RealtimeDegradation
from embodiment.safe_reason import describe_exception


class _RealtimeStatus:
    """State a host reads and the degradation ledger (mixin of :class:`RealtimeEars`)."""

    # -- state a host reads ------------------------------------------------

    @property
    def last_event_age(self) -> Optional[float]:
        """Seconds since the last event arrived, or ``None`` before the first.

        **Not a health signal on its own.** Keep-alive pongs are handled inside
        the transport and never surface here, so a large age means only that
        nobody has spoken — a silent room is silent. Liveness is
        :attr:`RealtimeConfig.liveness_bound` plus the drop record.
        """
        if self._last_event_at is None:
            return None
        return max(0.0, time.monotonic() - self._last_event_at)

    @property
    def latency(self) -> Optional[float]:
        """The transport's last measured ping/pong round trip, in seconds.

        ``None`` when no session is up or no round trip has completed yet.
        Read from the transport rather than timed here: the keep-alive is the
        transport's to run, and a second clock beside it would drift.
        """
        value = getattr(self._ws, "latency", None)
        return float(value) if isinstance(value, (int, float)) else None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def degraded(self) -> bool:
        return bool(self._degradations)

    @property
    def degradations(self) -> tuple[RealtimeDegradation, ...]:
        return tuple(self._degradations)

    @property
    def dropped_frames(self) -> int:
        return self._dropped_frames

    @property
    def dropped_bytes(self) -> int:
        return self._dropped_bytes

    @property
    def queued_bytes(self) -> int:
        return self._queued_bytes

    @property
    def session_id(self) -> str:
        return self._session_id

    def status(self) -> dict[str, Any]:
        """A JSON-safe snapshot. Carries no key, no transcript, no frame.

        The three liveness fields exist so a host can *see* deafness rather
        than infer it from ``connected``: ``liveness_bound_s`` is the worst
        case this session was configured to tolerate, ``last_event_age_s`` is
        how long since anybody spoke (see :attr:`last_event_age` — silence is
        not sickness), and ``latency_s`` is the transport's last round trip.
        """
        with self._lock:
            queued_frames = len(self._queue)
            queued_bytes = self._queued_bytes
        age = self.last_event_age
        latency = self.latency
        return {
            "gateway": self.config.gateway_url,
            "connected": self._connected,
            "degraded": self.degraded,
            "session_id": self._session_id,
            "queued_frames": queued_frames,
            "queued_bytes": queued_bytes,
            "dropped_frames": self._dropped_frames,
            "dropped_bytes": self._dropped_bytes,
            "max_queue_bytes": self.config.max_queue_bytes,
            "ping_interval_s": self.config.ping_interval,
            "ping_timeout_s": self.config.ping_timeout,
            "close_handshake_timeout_s": self.config.close_handshake_timeout,
            "liveness_bound_s": self.config.liveness_bound,
            "last_event_age_s": None if age is None else round(age, 3),
            "latency_s": None if latency is None else round(latency, 4),
            "server_errors": self._server_errors,
            "degradations_evicted": self._degradations_evicted,
            "degradations": [d.to_dict() for d in self._degradations],
        }

    def __repr__(self) -> str:
        return (
            f"RealtimeEars(gateway={self.config.gateway_url!r}, "
            f"connected={self._connected}, degradations={len(self._degradations)})"
        )

    # -- recording ---------------------------------------------------------

    def _record(self, code: str, reason: str = "", *, once: bool = False) -> None:
        """Append one degradation. ``once`` collapses a repeating fault.

        The counters behind a collapsed fault keep counting — only the record
        is suppressed, so a host still sees the magnitude in :meth:`status`.
        """
        if once:
            if code in self._recorded_once:
                return
            self._recorded_once.add(code)
        record = RealtimeDegradation(code=code, reason=_safe(reason, self.config.api_key))
        self._append_degradation(record)
        if self._on_degrade is not None:
            try:
                self._on_degrade(record)
            except Exception as exc:  # noqa: BLE001  # the record is already stored
                # The degradation IS recorded above, unconditionally and first.
                # Only the host's optional notification hook failed, and a hook
                # that raises must not take down the ear it was watching.
                self._append_degradation(
                    RealtimeDegradation(
                        code="realtime-degrade-hook-failed",
                        reason=_safe(describe_exception(exc), self.config.api_key),
                    )
                )

    def _append_degradation(self, record: RealtimeDegradation) -> None:
        """Append under the bound; an eviction is counted, never silent."""
        if len(self._degradations) >= MAX_DEGRADATIONS:
            self._degradations_evicted += 1
        self._degradations.append(record)
