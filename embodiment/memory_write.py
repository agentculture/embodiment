"""Writes of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
from typing import Any, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory_codes import (
    CODE_ABANDONED_REMEMBER,
    CODE_CLOSED,
    CODE_REMEMBER_DEFERRED,
    CODE_SATURATED,
)
from embodiment.memory_common import (
    _CLOSED_REASON,
    DEFAULT_TYPE,
    DEFAULT_WRITE_DEADLINE,
    INGEST_SCOPE,
    INGEST_VISIBILITY,
    PRIVATE,
    _usable_id,
)
from embodiment.memory_helpers import (
    _SATURATED_REASON,
    _degradation,
    _failure_code,
    _hash_clash,
    _shown_id,
)
from embodiment.memory_results import IngestResult, RememberResult
from embodiment.memory_tallies import _IngestTally
from embodiment.safe_reason import safe_label


class _RoomWrite:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    # -- writing ------------------------------------------------------------

    def remember(
        self,
        text: str,
        *,
        visibility: str = PRIVATE,
        record_id: Optional[str] = None,
        record_type: str = DEFAULT_TYPE,
        metadata: Optional[Mapping[str, Any]] = None,
        added_by: Optional[str] = None,
        now: Optional[datetime] = None,
        deadline: float = DEFAULT_WRITE_DEADLINE,
    ) -> RememberResult:
        """Write one heard line into the pinned store, bounded by *deadline*.

        Private unless *visibility* says otherwise.

        **The write runs in the executor and only the wait is bounded**, for the
        reason set out in the module docstring: the work itself is a local
        append, but it queues behind ``continuity._STORE_LOCK``, which a hung
        recall can hold for as long as eidetic's embedder timeout. A synchronous
        write was measured stalling a turn for 5.90 s behind a read whose own
        deadline had been honoured.

        Three outcomes, and no fourth:

        * confirmed — ``ok=True``, the store wrote it;
        * **deferred** — ``ok=False`` with :data:`CODE_REMEMBER_DEFERRED`. The
          same job is still running and will land; a later failure is recorded
          as :data:`CODE_ABANDONED_REMEMBER` on :attr:`abandoned`;
        * **refused** — ``ok=False`` with :data:`CODE_SATURATED` or
          :data:`CODE_CLOSED`, which say in words that the text was *not*
          written.

        Never raises.
        """
        moment = now if now is not None else datetime.now(timezone.utc)
        try:
            record = self._build(text, record_id, record_type, metadata, added_by, moment)
        except (TypeError, ValueError, AttributeError) as exc:
            return RememberResult(
                ok=False,
                record_id=None,
                visibility=visibility,
                degradation=_degradation(
                    "remember",
                    continuity.CODE_INVALID_RECORD,
                    "unusable text for a memory record",
                    exc,
                ),
            )

        identifier = str(record["id"])
        writer = added_by if added_by is not None else self._added_by

        def write() -> Any:
            refusal = self._root_refusal()
            if refusal is not None:
                return continuity.RememberOutcome(ok=False, record_id=None, degradation=refusal)
            outcome = self._remember_fn(
                record,
                data_dir=self._data_dir,
                scope=self._scope,
                visibility=visibility,
                added_by=writer,
                backend=self._backend,
            )
            # Inside the worker, so the chmod is inside the caller's deadline
            # and a slow filesystem cannot stall the turn on this either.
            self._tighten_scope()
            if getattr(outcome, "ok", False):
                self._wake_backfill()
            return outcome

        future, refusal = self._submit(write, record_id=identifier)
        if future is None:
            return RememberResult(
                ok=False,
                record_id=identifier,
                visibility=visibility,
                degradation=_degradation(
                    "remember",
                    refusal or CODE_CLOSED,
                    f"record {safe_label(identifier)} was NOT written: "
                    + (_SATURATED_REASON if refusal == CODE_SATURATED else _CLOSED_REASON),
                ),
            )

        try:
            outcome = future.result(timeout=max(0.0, float(deadline)))
        except FutureTimeoutError:
            self._reap_write(future, identifier, deadline)
            return RememberResult(
                ok=False,
                record_id=identifier,
                visibility=visibility,
                degradation=_degradation(
                    "remember",
                    CODE_REMEMBER_DEFERRED,
                    f"record {safe_label(identifier)} did not confirm within {deadline}s and is "
                    "still being written in the background; a failure will be "
                    "recorded on the abandoned ledger",
                ),
            )
        except Exception as exc:  # noqa: BLE001  # a store failure never reaches the host
            return RememberResult(
                ok=False,
                record_id=identifier,
                visibility=visibility,
                degradation=_degradation(
                    "remember",
                    _failure_code(exc),
                    "the store seam failed",
                    exc,
                ),
            )

        return RememberResult(
            ok=bool(getattr(outcome, "ok", False)),
            record_id=getattr(outcome, "record_id", None) or identifier,
            visibility=visibility,
            degradation=self._safe_degradation(getattr(outcome, "degradation", None)),
            raw=getattr(outcome, "raw", None),
        )

    def _prepare_ingest(
        self, raw: Any, moment: datetime
    ) -> tuple[dict[str, Any], str | None] | str:
        """``(eidetic record, supersedes)`` or a fixed reason string. Never raises.

        Scope, visibility and lifecycle are NEVER taken from the record: the
        ingest scope is this layer's to name, whatever the file said.
        """
        if not isinstance(raw, Mapping):
            return "a record must be a mapping"
        identifier = _usable_id(raw.get("id"))
        if identifier is None:
            return "unusable record id"
        text = raw.get("text")
        if not isinstance(text, str) or not text.strip():
            return "text must be a non-empty string"
        record_type = raw.get("type")
        if not isinstance(record_type, str) or not record_type.strip():
            return "type must be a non-empty string"
        metadata = raw.get("metadata")
        if metadata is not None and not isinstance(metadata, Mapping):
            return "metadata must be a mapping"
        record: dict[str, Any] = {
            "id": identifier,
            "text": text,
            "type": record_type,
            "created": raw.get("created") or moment.isoformat(),
            "metadata": dict(metadata) if metadata else {},
            "added_by": raw.get("added_by") or self._added_by,
        }
        supersedes = raw.get("supersedes")
        if supersedes is not None:
            replaced = _usable_id(supersedes)
            if replaced is None:
                return "unusable supersedes id"
            record["supersedes"] = replaced
            return record, replaced
        return record, None

    def ingest_records(
        self,
        records: Iterable[Any],
        *,
        deadline: float = DEFAULT_WRITE_DEADLINE,
        now: Optional[datetime] = None,
    ) -> IngestResult:
        """Write stamped ingest records into the private ingest scope, in order.

        Each record is ONE executor job holding ``continuity._STORE_LOCK`` once:
        it enumerates the scope, detects a text-hash collision, writes the record,
        and — when the record carries ``supersedes`` — flips the superseded
        record's lifecycle before the job returns. A recall after the batch is
        reported done therefore never returns the superseded record, and nothing
        relies on a later ``eidetic sweep``. *deadline* bounds each record's wait.

        **Collapse.** data-refinery's files backend deletes an older record whose
        text hash matches a new id. That is detected BEFORE the write: the new
        record is not written, the older one is left alone, and the pair is
        reported in :attr:`IngestResult.collapsed` with a recorded degradation.
        The one exception is a record whose hash matches the very record it
        supersedes — that write goes ahead (the backend replaces the superseded
        record, which is the intent) and is reported in both lists.

        A refused or deferred record stops the batch; the rest come back as
        ``not_attempted``. Every write is an idempotent upsert, so a caller retries
        the whole batch. Never raises.
        """
        moment = now if now is not None else datetime.now(timezone.utc)
        try:
            items = list(records)
        except Exception as exc:  # noqa: BLE001  # an unreadable batch is a degradation
            return IngestResult(
                ok=False,
                degradations=(
                    _degradation(
                        "ingest", continuity.CODE_INVALID_RECORD, "the batch was unreadable", exc
                    ),
                ),
            )
        tally = _IngestTally()
        halted_at: Optional[int] = None
        for position, raw in enumerate(items):
            prepared = self._prepare_ingest(raw, moment)
            if isinstance(prepared, str):
                tally.invalid(raw, prepared)
                continue
            record, replaced = prepared
            identifier = str(record["id"])
            status, value, degradation = self._run_job(
                lambda record=record, replaced=replaced: self._ingest_one(record, replaced),
                identifier,
                deadline,
                verb="ingest",
                code=CODE_ABANDONED_REMEMBER,
            )
            if status == "ok":
                tally.outcome(identifier, value)
                continue
            tally.job_failed(identifier, value, degradation)
            if status in ("refused", "deferred"):
                halted_at = position + 1
                break
        rest = items[halted_at:] if halted_at is not None else []
        return tally.result(tuple(_shown_id(raw) for raw in rest))

    def _ingest_one(
        self, record: dict[str, Any], replaced: Optional[str]
    ) -> tuple[str, Any, Optional[str]]:
        """The worker: ``(kind, detail, flipped_id)`` under ONE store-lock hold.

        *kind* is ``written``, ``collapsed`` (detail: the existing id),
        ``replaced`` (detail: the superseded id the backend replaced) or
        ``failed`` (detail: a Degradation).
        """
        refusal = self._root_refusal()
        if refusal is not None:
            return "failed", refusal, None
        digest = hashlib.sha256(str(record["text"]).encode("utf-8")).hexdigest()
        with continuity._STORE_LOCK:
            existing = self._list_fn(
                data_dir=self._data_dir,
                scope=INGEST_SCOPE,
                visibility=INGEST_VISIBILITY,
                backend=self._backend,
            )
            clash = _hash_clash(existing, digest, record["id"])
            if clash is not None and clash != replaced:
                return "collapsed", clash, None
            outcome = self._remember_fn(
                record,
                data_dir=self._data_dir,
                scope=INGEST_SCOPE,
                visibility=INGEST_VISIBILITY,
                added_by=record.get("added_by"),
                backend=self._backend,
            )
            if not getattr(outcome, "ok", False):
                return "failed", self._safe_degradation(getattr(outcome, "degradation", None)), None
            flipped: Optional[str] = None
            if replaced is not None and replaced != record["id"] and clash is None:
                flipped, seam = self._flip_superseded(replaced)
                if seam is not None:
                    return "failed", seam, None
            self._tighten_scope(INGEST_SCOPE)
        self._wake_backfill()
        if clash is not None:
            return "replaced", clash, None
        return "written", None, flipped

    def _flip_superseded(self, replaced: str) -> tuple[Optional[str], Optional[Degradation]]:
        """Archive the record *replaced* names: ``(flipped id, failure)``. Lock held by caller.

        An unknown or already-hidden superseded record is a fact, not a fault:
        ``(None, None)``.
        """
        flip = self._archive_fn(
            replaced,
            data_dir=self._data_dir,
            scope=INGEST_SCOPE,
            visibility=INGEST_VISIBILITY,
            backend=self._backend,
        )
        if getattr(flip, "ok", False):
            return replaced, None
        seam = self._safe_degradation(getattr(flip, "degradation", None))
        if getattr(seam, "code", None) in (
            continuity.CODE_RECORD_NOT_FOUND,
            continuity.CODE_ALREADY_ARCHIVED,
        ):
            return None, None
        return None, seam
