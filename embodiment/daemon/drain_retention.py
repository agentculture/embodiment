"""embodiment.daemon.drain_retention — the retention ledger of the drain.

Moved out of ``embodiment.daemon.drain`` unchanged; ``drain`` re-exports every name.
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any, Mapping

from embodiment.daemon.drain_types import (
    _LEDGER_VERSION,
    APP_INGEST_LEDGER,
    APP_INGEST_RETENTION_FAILED,
    APP_INGEST_RETENTION_UNDATED,
    RETENTION_DAYS,
    RETENTION_LEDGER_NAME,
    RETENTION_RETRY_S,
    _first_code,
    _label,
    _parse_date,
    _Pass,
)
from embodiment.daemon.state import atomic_write_bytes


class _DrainRetention:
    """Methods of ``Drain``, moved here unchanged."""

    @property
    def ledger_path(self) -> Path:
        return self._spool.root / RETENTION_LEDGER_NAME

    def _load_ledger(self) -> None:
        if self._ledger is not None:
            return
        self._ledger = set()
        try:
            raw = self.ledger_path.read_text("utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            self._record(APP_INGEST_LEDGER, f"retention ledger unreadable: {type(exc).__name__}")
            return
        try:
            data = json.loads(raw)
            dates = data["issue_dates"]
            if not isinstance(dates, list):
                raise TypeError("issue_dates")
        except (ValueError, KeyError, TypeError) as exc:
            self._record(APP_INGEST_LEDGER, f"retention ledger malformed: {type(exc).__name__}")
            return
        self._ledger = {d for d in dates if isinstance(d, str) and _parse_date(d) is not None}

    def _save_ledger(self) -> None:
        body = {"version": _LEDGER_VERSION, "issue_dates": sorted(self._ledger or ())}
        try:
            self._spool.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write_bytes(self.ledger_path, json.dumps(body, sort_keys=True).encode("utf-8"))
        except OSError as exc:
            self._record(APP_INGEST_LEDGER, f"retention ledger not written: {type(exc).__name__}")

    def _track_issue_dates(self, records: list[Any]) -> None:
        """Note every newspaper issue_date BEFORE the batch is applied."""
        if self._ledger is None:
            self._ledger = set()
        added = False
        for raw in records:
            meta = raw.get("metadata") if isinstance(raw, Mapping) else None
            if isinstance(meta, Mapping) and meta.get("source") == "newspaper":
                added = self._track_issue(meta.get("issue_date")) or added
        if added:
            self._save_ledger()

    def _track_issue(self, issue: Any) -> bool:
        """Ledger one newspaper issue_date; ``True`` when it was newly added."""
        if not isinstance(issue, str) or _parse_date(issue) is None:
            self._note_undated(_label(issue))
            return False
        if self._ledger is None or issue in self._ledger:
            return False
        self._ledger.add(issue)
        if self._expired(issue):
            self._retention_due_at = 0.0  # already past retention: check now
        return True

    def _note_undated(self, shown: str) -> None:
        if shown in self._undated:
            return
        self._undated.add(shown)
        self._record(
            APP_INGEST_RETENTION_UNDATED,
            f"newspaper issue_date {shown} is not YYYY-MM-DD; "
            "its items will not be archived by retention",
        )

    def _expired(self, issue: str) -> bool:
        day = _parse_date(issue)
        if day is None:
            return False
        today = _dt.datetime.fromtimestamp(self._clock(), _dt.timezone.utc).date()
        return (today - day).days >= RETENTION_DAYS

    def _retention(self, budget: _Pass) -> tuple[tuple[str, ...], bool]:
        """``(issues archived, budget exhausted)``. Pure date math unless one expired."""
        now = self._clock()
        # The same guard against a clock stepped backwards as the retry backoff.
        if 0.0 < self._retention_due_at - now <= max(self._retention_interval, RETENTION_RETRY_S):
            return (), False
        expired = sorted(d for d in (self._ledger or ()) if self._expired(d))
        archived: list[str] = []
        for issue in expired:
            if not budget.can_start():
                return tuple(archived), True  # still due: the next pass continues
            if not self._archive_issue(issue, budget, now):
                if archived:
                    self._save_ledger()
                return tuple(archived), False
            archived.append(issue)
        if archived:
            self._save_ledger()
        self._spool.purge_failed(now)
        self._forward_spool()
        self._last_retention_at = now
        self._retention_due_at = now + self._retention_interval
        return tuple(archived), False

    def _archive_issue(self, issue: str, budget: _Pass, now: float) -> bool:
        """Archive one expired issue; ``False`` (retry scheduled) when it did not work."""
        deadline = min(self._record_deadline, budget.remaining())
        result = self._memory.forget_source("newspaper", issue, deadline=deadline)
        if not result.ok:
            code = result.failed[0][1] if result.failed else _first_code(result.degradations)
            self._record(
                APP_INGEST_RETENTION_FAILED,
                f"newspaper issue {issue} not archived ({code}); "
                f"retried in {RETENTION_RETRY_S:.0f}s",
            )
            self._retention_due_at = now + RETENTION_RETRY_S
            return False
        if self._ledger is not None:
            self._ledger.discard(issue)
        self._counts["forgets_archived"] += len(result.archived)
        self._counts["retention_archived_issues"] += 1
        return True
