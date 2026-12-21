"""embodiment.daemon.drain.types — the codes, limits and report of the drain.

Moved out of ``embodiment.daemon.drain`` unchanged; ``drain`` re-exports every name.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment import continuity
from embodiment import memory as mem

#: A record memory refused as invalid; the batch will end in failed/.
APP_INGEST_RECORD_REFUSED = "app-ingest-record-refused"


#: A record's job did not confirm within its deadline; the batch stays queued.
APP_INGEST_RECORD_DEFERRED = "app-ingest-record-deferred"


#: A record failed transiently (store error, saturated, closed); the batch stays queued.
APP_INGEST_RECORD_FAILED = "app-ingest-record-failed"


#: A record's text matched another record's text; it was not written (or replaced).
APP_INGEST_COLLAPSED = "app-ingest-collapsed"


#: A batch was moved to failed/ (by the drain, or by the spool as unreadable).
APP_INGEST_BATCH_FAILED = "app-ingest-batch-failed"


#: Any other spool degradation (a done/ or failed/ move that did not happen, ...).
APP_INGEST_SPOOL = "app-ingest-spool"


#: An expired newspaper issue could not be archived; retried at the next check.
APP_INGEST_RETENTION_FAILED = "app-ingest-retention-failed"


#: A newspaper issue_date is not an ISO date, so retention cannot age it.
APP_INGEST_RETENTION_UNDATED = "app-ingest-retention-undated"


#: The retention ledger could not be read or written.
APP_INGEST_LEDGER = "app-ingest-ledger"


CODES = (
    APP_INGEST_RECORD_REFUSED,
    APP_INGEST_RECORD_DEFERRED,
    APP_INGEST_RECORD_FAILED,
    APP_INGEST_COLLAPSED,
    APP_INGEST_BATCH_FAILED,
    APP_INGEST_SPOOL,
    APP_INGEST_RETENTION_FAILED,
    APP_INGEST_RETENTION_UNDATED,
    APP_INGEST_LEDGER,
)


#: Share of the heartbeat a pass may take; the other half is the rest of pump().
HEARTBEAT_SHARE = 0.5


#: Below this much remaining budget a record job is not started: its deadline would
#: be shorter than a healthy files-backend write (~10 ms measured at N=3) by margin,
#: and a spuriously deferred write costs a recorded stall.
MIN_RECORD_BUDGET_S = 0.05


#: First retry delay of a stalled head batch; doubles per consecutive stall.
RETRY_BACKOFF_S = 2.0


#: Ceiling of that backoff: at most ~1440 retries (and fsynced spool records) a day.
MAX_RETRY_BACKOFF_S = 60.0


#: Operator decision q7: an issue is archived this many days after its issue date.
RETENTION_DAYS = 30


#: How often the ledger is checked. One day would already meet "archived by 31";
#: an hour leaves 23 hours of margin for downtime and a failed attempt's retry.
RETENTION_INTERVAL_S = 3600.0


#: A failed retention archive is retried this soon rather than in an hour.
RETENTION_RETRY_S = 300.0


RETENTION_LEDGER_NAME = "newspaper-retention.json"


_LEDGER_VERSION = 1


#: Refused ids named in a failed/ reason (the spool caps the reason anyway).
_REASON_IDS = 5


_SPOOL_BATCH_FAILED = "spool-batch-failed"


RecordFn = Callable[[str, str], None]


def budget_for(poll_interval_s: float) -> float:
    """The pass budget for a heartbeat of *poll_interval_s*: half of it."""
    try:
        interval = float(poll_interval_s)
    except (TypeError, ValueError):
        interval = 0.5
    return max(0.0, interval) * HEARTBEAT_SHARE


@dataclass(frozen=True)
class DrainReport:
    """What one :meth:`Drain.drain_once` did. Ids and counts only, never text."""

    batches_done: tuple[str, ...] = ()
    batches_failed: tuple[str, ...] = ()
    records_applied: int = 0
    stalled: bool = False
    budget_exhausted: bool = False
    retention_archived: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "batches_done": list(self.batches_done),
            "batches_failed": list(self.batches_failed),
            "records_applied": self.records_applied,
            "stalled": self.stalled,
            "budget_exhausted": self.budget_exhausted,
            "retention_archived": list(self.retention_archived),
        }


class _Pass:
    """One pass's budget against the monotonic clock."""

    def __init__(self, budget: float, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self._end = monotonic() + max(0.0, budget)

    def remaining(self) -> float:
        return max(0.0, self._end - self._monotonic())

    def can_start(self) -> bool:
        return self.remaining() >= MIN_RECORD_BUDGET_S


def _parse_date(value: Any) -> Optional[_dt.date]:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return _dt.date.fromisoformat(value)
    except ValueError:
        return None


def _label(value: Any) -> str:
    """An id as a safe label; anything else as a placeholder. Never text."""
    if isinstance(value, str) and value and len(value) <= mem.HEADER_FIELD_LIMIT:
        if all(c in mem.HEADER_LABEL_CHARSET for c in value):
            return value
    return "(unusable id)"


def _first_code(degradations: Any) -> str:
    for degradation in degradations or ():
        code = getattr(degradation, "code", None)
        if isinstance(code, str):
            return code
    return continuity.CODE_SUBSYSTEM_ERROR
