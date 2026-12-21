"""The dashboard server's counters, redaction and status."""

from __future__ import annotations

from typing import Any

from embodiment.http.server.codes import MAX_DEGRADATION_CODES
from embodiment.http.server.util import _guard_status, redaction_forms


class _DashboardCounters:
    """The counters, the redaction list, the stream slots and the status snapshot."""

    def _degrade(self, code: str, reason: str) -> None:
        """Record one transition. Bounded, deduped, and never raises."""
        notify = False
        with self._lock:
            known = code in self.degradation_counts
            if not known and len(self.degradation_counts) >= MAX_DEGRADATION_CODES:
                self.degradations_dropped += 1
            else:
                self.degradation_counts[code] = self.degradation_counts.get(code, 0) + 1
                if not known:
                    self.degradations.append({"code": code, "reason": reason})
                    notify = True
        if notify and self._on_degrade is not None:
            try:
                self._on_degrade(code, reason)
            except Exception:  # noqa: BLE001  # a broken sink is counted, not raised
                with self._lock:
                    self.hook_errors += 1

    def _count_request(self) -> None:
        with self._lock:
            self._counters.requests_served += 1

    def _count_refusal(self, code: str) -> None:
        with self._lock:
            self._counters.requests_refused += 1
            self._counters.refusals_by_code[code] = self._counters.refusals_by_code.get(code, 0) + 1

    def _count_event(self) -> None:
        with self._lock:
            self._counters.events_streamed += 1

    def _count_disconnect(self) -> None:
        with self._lock:
            self._counters.streams_disconnected += 1

    def _count_stream_expired(self) -> None:
        with self._lock:
            self._counters.streams_expired += 1

    def _count_stream_timeout(self) -> None:
        with self._lock:
            self._counters.streams_timed_out += 1

    def add_redaction(self, *secrets: str) -> None:
        """Add secrets learned after start (a run token, D5 c75) to
        :attr:`redaction_forms`: an event carrying one is dropped from the stream."""
        forms = redaction_forms(secrets)
        if not forms:
            return
        with self._lock:
            self.redaction_forms = tuple(dict.fromkeys((*self.redaction_forms, *forms)))

    def _count_secret_drop(self) -> None:
        with self._lock:
            self._counters.events_dropped_for_secret += 1

    def _acquire_stream(self) -> bool:
        with self._lock:
            if self._streams_open >= max(1, int(self.config.max_streams)):
                self._counters.streams_refused += 1
                return False
            self._streams_open += 1
            self._counters.streams_started += 1
            return True

    def _release_stream(self) -> None:
        with self._lock:
            self._streams_open = max(0, self._streams_open - 1)
            self._counters.streams_finished += 1

    def _track(self, subscription: Any) -> None:
        with self._lock:
            self._subscriptions.add(subscription)

    def _untrack(self, subscription: Any) -> None:
        with self._lock:
            self._subscriptions.discard(subscription)

    def status(self) -> dict[str, Any]:
        """A JSON-serialisable snapshot. Carries no secret and no path a
        client chose — only this server's own configuration and counters."""
        with self._lock:
            counters = dict(vars(self._counters))
            counters["refusals_by_code"] = dict(self._counters.refusals_by_code)
            degradations = [dict(entry) for entry in self.degradations]
            counts = dict(self.degradation_counts)
            dropped = self.degradations_dropped
            hook_errors = self.hook_errors
            streams_open = self._streams_open
            controls_inflight = self._control_lane.inflight
            text_inflight = self._text_lane.inflight
        return {
            "bind": self.config.bind,
            "port": self.port,
            "public_bind": bool(self.config.bind_public),
            "dashboard": "present" if self.dist_dir and self.dist_dir.is_dir() else "absent",
            "dist_dir": str(self.dist_dir) if self.dist_dir is not None else None,
            "include_speech": bool(self.config.include_speech),
            "max_streams": int(self.config.max_streams),
            "streams_open": streams_open,
            "controls_inflight": controls_inflight,
            "text_inflight": text_inflight,
            "control_timeout_s": float(self.config.control_timeout_s),
            "closed": self._closed,
            "stopping": self._stopping.is_set(),
            "degradations": degradations,
            "degradation_counts": counts,
            "degradations_dropped": dropped,
            "hook_errors": hook_errors,
            **counters,
            # The guard's Access counters (t5): admitted, refused per code.
            **_guard_status(self.guard),
        }
