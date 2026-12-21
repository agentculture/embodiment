"""The arrival store's marks and reads (moved from :mod:`embodiment.arrivals.store`)."""

from __future__ import annotations

from typing import Any, Iterable, Optional

from embodiment.arrivals.store_common import ENTERED, _NotRead, relay_key


class _StoreRead:
    """Marking arrivals seen, entered or gone, and reading them back."""

    def mark_seen(self, arrival_ids: Iterable[str]) -> int:
        """Mark arrivals seen; how many changed. Unknown ids are ignored."""
        with self._lock:
            arrivals = self._load()
            changed = 0
            for key in arrival_ids:
                rec = arrivals.get(key)
                if rec is not None and not rec["seen"]:
                    rec["seen"] = True
                    changed += 1
            if changed:
                self._save(arrivals)
            return changed

    def mark_entered(self, arrival_ids: Iterable[str]) -> int:
        """Note that arrivals entered a completion (D5 t17): Gwen has read them, so they
        are not fed to a turn again. Separate from ``seen``, which only the operator sets.
        How many changed; unknown ids are ignored."""
        with self._lock:
            arrivals = self._load()
            changed = 0
            for key in arrival_ids:
                rec = arrivals.get(key)
                if rec is not None and not rec[ENTERED]:
                    rec[ENTERED] = True
                    changed += 1
            if changed:
                self._save(arrivals)
            return changed

    def mark_run_gone(self, run_id: str) -> int:
        """The core no longer has this run: its arrivals are shown as gone (not failed)."""
        with self._lock:
            arrivals = self._load()
            hit = [a for a in arrivals.values() if a["run_id"] == run_id and not a["gone"]]
            for rec in hit:
                rec["gone"] = True
            if hit:
                self._save(arrivals)
            return len(hit)

    # -- reading -----------------------------------------------------------------------
    def get(self, arrival_id: str) -> Optional[dict[str, Any]]:
        """The arrival under its id: a run reader's as it gave it, a relayed event's as
        :func:`relay_key` of the relay's id."""
        with self._lock:
            rec = self._load().get(arrival_id)
            return dict(rec) if rec else None

    def has_relayed(self, event_id: str) -> bool:
        """Whether the relayed event *event_id* is known: a repeat of it is a duplicate."""
        with self._lock:
            arrivals = self._load()
            return relay_key(event_id) in arrivals or self._relay_remembered(
                event_id, self._clock()
            )

    def list(
        self, since: Optional[float] = None, unseen_only: bool = False
    ) -> list[dict[str, Any]]:
        """Arrivals oldest first by received time; ``since`` keeps those received after it
        (what a page that reconnects needs)."""
        with self._lock:
            now = self._clock()
            arrivals = self._load()
            if self._prune(arrivals, now):
                self._save(arrivals)
            found = [
                a
                for a in arrivals.values()
                if (since is None or a["received_at"] > since) and not (unseen_only and a["seen"])
            ]
            found.sort(key=lambda a: (a["received_at"], a["arrival_id"]))
            return [dict(a) for a in found]

    def unseen_count(self) -> int:
        return len(self.list(unseen_only=True))

    def status(self) -> dict[str, Any]:
        """Counts for the status page: kept, unseen, and the drops since the file began."""
        with self._lock:
            arrivals = self._load()
            return {
                "available": not isinstance(arrivals, _NotRead),
                "kept": len(arrivals),
                "unseen": sum(1 for a in arrivals.values() if not a["seen"]),
                **self._counters,
                "save_failures": self.save_failures,
                "unreadable": self.unreadable,
                "read_failures": self.read_failures,
            }
