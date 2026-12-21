"""embodiment.daemon.drain_service — the drain, the daemon's single writer for the ingest spool.

Moved out of ``embodiment.daemon.drain`` unchanged; ``drain`` re-exports every name.
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from typing import Any, Callable, Mapping, Optional

from embodiment import continuity
from embodiment import memory as mem
from embodiment.daemon.drain_retention import _DrainRetention
from embodiment.daemon.drain_types import (
    _REASON_IDS,
    _SPOOL_BATCH_FAILED,
    APP_INGEST_BATCH_FAILED,
    APP_INGEST_COLLAPSED,
    APP_INGEST_RECORD_DEFERRED,
    APP_INGEST_RECORD_FAILED,
    APP_INGEST_RECORD_REFUSED,
    APP_INGEST_SPOOL,
    MAX_RETRY_BACKOFF_S,
    RETENTION_DAYS,
    RETENTION_INTERVAL_S,
    RETRY_BACKOFF_S,
    DrainReport,
    RecordFn,
    _first_code,
    _label,
    _Pass,
)
from embodiment.ingest import contract
from embodiment.ingest.spool import Batch, Spool
from embodiment.safe_reason import safe_label


class Drain(_DrainRetention):
    """The daemon-side single writer. Construct once; call :meth:`drain_once` per tick.

    *clock* is wall time (epoch seconds) for retention dates, backoff and status;
    *monotonic* bounds the pass budget. Both are injectable for tests.
    """

    def __init__(
        self,
        spool: Spool,
        memory: mem.RoomMemory,
        *,
        record: Optional[RecordFn] = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        record_deadline: float = mem.DEFAULT_WRITE_DEADLINE,
        retention_interval_s: float = RETENTION_INTERVAL_S,
    ) -> None:
        self._spool = spool
        self._memory = memory
        self._record_fn = record
        self._clock = clock
        self._monotonic = monotonic
        self._record_deadline = max(0.0, float(record_deadline))
        self._retention_interval = max(0.0, float(retention_interval_s))
        self._lock = threading.Lock()  # one pass at a time (pump and close may both call)

        self._cursor: dict[str, int] = {}
        self._refused: dict[str, list[str]] = {}
        self._spool_seen = 0
        self._stall_key: Optional[tuple[str, int]] = None
        self._stall_code: Optional[str] = None
        self._stall_count = 0
        self._retry_at = 0.0

        self._ledger: Optional[set[str]] = None  # loaded lazily on the first pass
        self._undated: set[str] = set()
        self._retention_due_at = 0.0  # the first pass after a start checks

        self._counts = {
            "batches_done": 0,
            "batches_failed": 0,
            "records_written": 0,
            "records_collapsed": 0,
            "records_refused": 0,
            "forgets_archived": 0,
            "stalls": 0,
            "retention_archived_issues": 0,
            "record_errors": 0,
            "busy_skips": 0,
        }
        self._last_pass_at: Optional[float] = None
        self._last_retention_at: Optional[float] = None

    # ── recording ────────────────────────────────────────────────────────

    def _record(self, code: str, reason: str) -> None:
        if self._record_fn is None:
            return
        try:
            self._record_fn(code, reason)
        except Exception:  # noqa: BLE001  # a broken sink must not break the drain
            self._counts["record_errors"] += 1

    def _forward_spool(self) -> None:
        """Every new spool degradation, under an app-ingest-* code."""
        entries = self._spool.degradations
        for code, detail in entries[self._spool_seen :]:
            if code == _SPOOL_BATCH_FAILED:
                self._record(APP_INGEST_BATCH_FAILED, str(detail))
            else:
                self._record(APP_INGEST_SPOOL, f"{code}: {detail}")
        self._spool_seen = len(entries)

    # ── the pass ─────────────────────────────────────────────────────────

    def drain_once(self, budget: float) -> DrainReport:
        """Apply what fits in *budget* seconds. Never raises, never blocks past it.

        A pass that finds another pass running returns at once (counted).
        """
        if not self._lock.acquire(blocking=False):
            self._counts["busy_skips"] += 1
            return DrainReport()
        try:
            return self._pass(_Pass(budget, self._monotonic))
        except Exception as exc:  # noqa: BLE001  # degrade, never raise (C3)
            self._record(APP_INGEST_RECORD_FAILED, f"drain pass failed: {type(exc).__name__}")
            return DrainReport(stalled=True)
        finally:
            self._lock.release()

    def _pass(self, budget: _Pass) -> DrainReport:
        now = self._clock()
        self._last_pass_at = now
        self._load_ledger()
        done: list[str] = []
        failed: list[str] = []
        applied = 0
        stalled = False
        exhausted = False
        # A wall clock stepped backwards (NTP at boot) must not stretch a backoff:
        # a retry further away than the longest backoff is due now.
        if 0.0 < self._retry_at - now <= MAX_RETRY_BACKOFF_S:
            stalled = True
        else:
            applied, stalled, exhausted = self._apply_batches(budget, done, failed)
        archived: tuple[str, ...] = ()
        if not stalled and not exhausted:
            archived, exhausted = self._retention(budget)
        return DrainReport(
            batches_done=tuple(done),
            batches_failed=tuple(failed),
            records_applied=applied,
            stalled=stalled,
            budget_exhausted=exhausted,
            retention_archived=archived,
        )

    def _apply_batches(
        self, budget: _Pass, done: list[str], failed: list[str]
    ) -> tuple[int, bool, bool]:
        """Apply the inbox head-first. ``(records applied, stalled, budget exhausted)``.

        Only names are listed up front; each batch is read just before it is applied and
        only while budget remains, so a deep inbox costs a pass one parse, not all of them.
        """
        names = self._spool.pending_names()
        live = {n[: -len(".json")] for n in names}
        for stale in [k for k in self._cursor if k not in live]:
            self._cursor.pop(stale, None)
            self._refused.pop(stale, None)
        applied = 0
        for name in names:
            if not budget.can_start():
                self._forward_spool()
                return applied, False, True
            batch = self._spool.load(name)
            self._forward_spool()
            if batch is None:  # unreadable: the spool moved it to failed/ and recorded it
                continue
            outcome, count = self._apply(batch, budget)
            applied += count
            if outcome == "done":
                done.append(batch.batch_id)
            elif outcome == "failed":
                failed.append(batch.batch_id)
            else:  # "stalled" or "budget"
                return applied, outcome == "stalled", outcome == "budget"
        return applied, False, False

    def _apply(self, batch: Batch, budget: _Pass) -> tuple[str, int]:
        """``(outcome, records applied)``; outcome is done/failed/stalled/budget."""
        records = batch.records
        start = self._cursor.get(batch.batch_id, 0)
        if start == 0 and batch.kind == "ingest":
            self._track_issue_dates(records)
        refused = self._refused.setdefault(batch.batch_id, [])
        applied = 0
        for index in range(start, len(records)):
            if not budget.can_start():
                self._cursor[batch.batch_id] = index
                return "budget", applied
            deadline = min(self._record_deadline, budget.remaining())
            verdict, label, code = self._apply_one(batch.kind, records[index], deadline)
            if verdict == "transient":
                self._cursor[batch.batch_id] = index
                self._stall(batch.batch_id, index, label, code)
                return "stalled", applied
            if verdict == "refused":
                refused.append(label)
                self._counts["records_refused"] += 1
                self._record(
                    APP_INGEST_RECORD_REFUSED,
                    f"batch {batch.batch_id}: record {label} refused ({code})",
                )
            else:
                applied += 1
            self._cursor[batch.batch_id] = index + 1
            self._clear_stall()
        return self._finish(batch, refused), applied

    def _finish(self, batch: Batch, refused: list[str]) -> str:
        if refused:
            shown = ", ".join(refused[:_REASON_IDS])
            more = f" (+{len(refused) - _REASON_IDS} more)" if len(refused) > _REASON_IDS else ""
            ok = self._spool.mark_failed(
                batch, f"{len(refused)} record(s) refused as invalid: {shown}{more}"
            )
            outcome = "failed"
        else:
            ok = self._spool.mark_done(batch)
            outcome = "done"
        self._forward_spool()
        if not ok:
            # The move did not happen (recorded by the spool): back off and retry it;
            # the cursor sits at the end, so nothing is re-applied first.
            self._stall(batch.batch_id, len(batch.records), "(receipt)", "spool-move-failed")
            return "stalled"
        self._cursor.pop(batch.batch_id, None)
        self._refused.pop(batch.batch_id, None)
        self._counts["batches_done" if outcome == "done" else "batches_failed"] += 1
        self._clear_stall()
        return outcome

    # ── one record ───────────────────────────────────────────────────────

    def _apply_one(self, kind: str, raw: Any, deadline: float) -> tuple[str, str, str]:
        """``(verdict, id label, code)``; verdict is ok, refused or transient."""
        if kind == "forget":
            return self._forget_one(raw, deadline)
        result = self._memory.ingest_records([raw], deadline=deadline, now=self._now_dt())
        label = _label(raw.get("id") if isinstance(raw, Mapping) else None)
        for degradation in result.degradations:
            if degradation.code == mem.CODE_INGEST_COLLAPSED:
                self._record(APP_INGEST_COLLAPSED, degradation.reason)
        if result.ok:
            self._counts["records_written"] += len(result.written)
            self._counts["records_collapsed"] += sum(
                1 for rid, _ in result.collapsed if rid not in result.written
            )
            return "ok", label, ""
        code = result.failed[0][1] if result.failed else mem.CODE_INGEST_NOT_ATTEMPTED
        if code == continuity.CODE_INVALID_RECORD:
            return "refused", label, code
        return "transient", label, code

    def _forget_one(self, raw: Any, deadline: float) -> tuple[str, str, str]:
        if not isinstance(raw, Mapping):
            return "refused", "(not a record)", continuity.CODE_INVALID_RECORD
        if "id" in raw:
            stored = contract.stored_id(raw.get("id"))
            if stored is None:
                return "refused", "(unusable id)", continuity.CODE_INVALID_RECORD
            label = stored
            result = self._memory.forget_ids([stored], deadline=deadline)
        else:
            source, source_id = raw.get("source"), raw.get("source_id")
            if (
                contract.source_refusal(source) is not None
                or not isinstance(source_id, str)
                or not source_id.strip()
            ):
                return "refused", "(unusable source)", continuity.CODE_INVALID_RECORD
            label = f"{safe_label(source)}/{_label(source_id)}"
            result = self._memory.forget_source(source, source_id, deadline=deadline)
        if result.ok:
            self._counts["forgets_archived"] += len(result.archived)
            return "ok", label, ""
        code = result.failed[0][1] if result.failed else _first_code(result.degradations)
        if code == continuity.CODE_INVALID_RECORD:
            return "refused", label, code
        return "transient", label, code

    # ── stalls ───────────────────────────────────────────────────────────

    def _stall(self, batch_id: str, index: int, label: str, code: str) -> None:
        key = (batch_id, index)
        self._stall_count = self._stall_count + 1 if key == self._stall_key else 1
        backoff = min(MAX_RETRY_BACKOFF_S, RETRY_BACKOFF_S * (2 ** (self._stall_count - 1)))
        self._retry_at = self._clock() + backoff
        if key != self._stall_key or code != self._stall_code:
            self._counts["stalls"] += 1
            deferred = code == mem.CODE_REMEMBER_DEFERRED
            self._record(
                APP_INGEST_RECORD_DEFERRED if deferred else APP_INGEST_RECORD_FAILED,
                f"batch {batch_id}: record {label} not applied ({code}); "
                f"the batch stays queued and is retried in {backoff:.0f}s",
            )
        self._stall_key, self._stall_code = key, code

    def _clear_stall(self) -> None:
        self._stall_key = None
        self._stall_code = None
        self._stall_count = 0
        self._retry_at = 0.0

    # ── retention ────────────────────────────────────────────────────────

    # ── status ───────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        """Spool counts plus what the drain has done. Ids and counts only. Never raises."""
        now = self._clock()
        try:
            spool = self._spool.status(now)
            inbox: dict[str, Any] = {
                "pending": spool.pending,
                "done": spool.done,
                "failed": spool.failed,
                "oldest_pending_age_s": spool.oldest_pending_age_s,
            }
        except Exception as exc:  # noqa: BLE001  # status is a report, never a failure
            inbox = {"error": type(exc).__name__}
        return {
            "inbox": inbox,
            **dict(self._counts),
            "stalled": self._stall_key is not None,
            "stall_batch": self._stall_key[0] if self._stall_key else None,
            "stall_code": self._stall_code,
            "retry_at": self._retry_at or None,
            "last_pass_at": self._last_pass_at,
            "retention": {
                "days": RETENTION_DAYS,
                "tracked_issues": len(self._ledger or ()),
                "undated_issues": len(self._undated),
                "next_check_at": self._retention_due_at or None,
                "last_check_at": self._last_retention_at,
            },
        }

    def _now_dt(self) -> _dt.datetime:
        return _dt.datetime.fromtimestamp(self._clock(), _dt.timezone.utc)
