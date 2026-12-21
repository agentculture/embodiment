"""The arrival store's pruning and the relay ids it remembers (moved from
:mod:`embodiment.arrivals.store`)."""

from __future__ import annotations

from typing import Any

from embodiment.arrivals.store_common import (
    ORIGIN_RELAY,
    ORIGIN_RUN,
    RELAY_KEY_PREFIX,
    _prune_order,
)


class _StorePrune:
    """Which arrivals are kept, and the relay ids remembered against a replay."""

    # -- bounds ------------------------------------------------------------------------
    def _protected(self, arrival: dict[str, Any]) -> bool:
        """An arrival of a run Gwen started that has not finished: never pruned."""
        run_id = arrival.get("run_id")
        return arrival["origin"] == ORIGIN_RUN and bool(run_id) and self._run_active(run_id)

    def _prune(self, arrivals: dict[str, dict[str, Any]], now: float) -> int:
        """Drop the arrivals past the age bound, then past the count cap in the order
        :data:`MAX_KEPT_ARRIVALS` states; an unfinished run's are kept. The ids of the
        relayed ones still inside the event age are remembered."""
        self._forget_relay_ids(now)
        prunable = [k for k, a in arrivals.items() if not self._protected(a)]
        old = [k for k in prunable if now - arrivals[k]["received_at"] > self._max_arrival_age_s]
        extra = len(arrivals) - len(old) - self._max_kept
        if extra > 0:
            gone = set(old)
            rest = [k for k in prunable if k not in gone]
            rest.sort(key=lambda k: _prune_order(arrivals[k], k))
            old.extend(rest[:extra])
        for key in old:
            self._remember_relayed(arrivals.pop(key), now)
        self._counters["pruned"] += len(old)
        return len(old)

    def _remember_relayed(self, arrival: dict[str, Any], now: float) -> None:
        key, received = arrival["arrival_id"], arrival["received_at"]
        if arrival["origin"] != ORIGIN_RELAY or now - received > self._max_event_age_s:
            return
        self._relay_ids[key[len(RELAY_KEY_PREFIX) :]] = received
        while len(self._relay_ids) > self._max_relay_ids:
            del self._relay_ids[min(self._relay_ids, key=self._relay_ids.__getitem__)]

    def _forget_relay_ids(self, now: float) -> None:
        old = [
            e for e, received in self._relay_ids.items() if now - received > self._max_event_age_s
        ]
        for event_id in old:
            del self._relay_ids[event_id]

    def _relay_remembered(self, event_id: str, now: float) -> bool:
        received = self._relay_ids.get(event_id)
        return received is not None and now - received <= self._max_event_age_s

    def prune(self) -> int:
        """Apply the bounds now; the number of arrivals removed."""
        with self._lock:
            arrivals = self._load()
            removed = self._prune(arrivals, self._clock())
            if removed:
                self._save(arrivals)
            return removed
