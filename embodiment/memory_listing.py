"""Listing of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

from typing import Any, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory_codes import CODE_ABANDONED_RECALL
from embodiment.memory_common import INGEST_SCOPE, INGEST_VISIBILITY, PRIVATE
from embodiment.memory_results import RecallResult


class _RoomListing:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    def list_ingest(self, *, deadline: float, record_type: Optional[str] = None) -> RecallResult:
        """Every ACTIVE ingest record (of *record_type*, when given), by enumeration.

        A read for a view that must show all of a kind - the to-dos page lists every
        ``action_item`` - so it never goes through a ranker that could drop one.
        *deadline* bounds the wait (the caller's own read bound; there is no default
        because an enumeration's cost is the store's size); ``mode`` is ``None``
        because nothing ranked. No ingest scope configured is an empty, ok listing. Never raises.
        """
        if self._ingest_scope is None:
            return RecallResult(ok=True, records=[], mode=None)
        status, value, degradation = self._shared_ingest_listing(deadline)
        if status != "ok":
            return RecallResult(
                ok=False, records=[], mode=None, degradations=tuple(d for d in (degradation,) if d)
            )
        records = [r for r in value if record_type is None or r.get("type") == record_type]
        return RecallResult(ok=True, records=records, mode=None)

    def list_own(self, *, deadline: float, record_type: Optional[str] = None) -> RecallResult:
        """Every ACTIVE record of this scope's private pool (of *record_type*), by enumeration.

        For a lookup that must not depend on a ranker: ``forget`` by text matches a
        translated record's kept original (``metadata.original``), which no recall mode
        searches (eidetic's exact mode reads only the text). *deadline* bounds the wait;
        ``mode`` is ``None`` because nothing ranked. Never raises.
        """
        status, value, degradation = self._run_job(
            lambda: self._enumerate_active([(self._scope, PRIVATE)]),
            "own-list",
            deadline,
            verb="recall",
            code=CODE_ABANDONED_RECALL,
        )
        if status != "ok":
            return RecallResult(
                ok=False, records=[], mode=None, degradations=tuple(d for d in (degradation,) if d)
            )
        records = [r for r in value if record_type is None or r.get("type") == record_type]
        return RecallResult(ok=True, records=records, mode=None)

    def _shared_ingest_listing(self, deadline: float) -> tuple[str, Any, Optional[Degradation]]:
        """ONE ingest enumeration at a time: join the one still running, else start one.

        Review of PR #98 (2026-10-24): an enumeration runs under the store lock and
        holds an in-flight slot; one whose caller's deadline passed keeps running
        (abandoned, reaped), and every later page load started another beside it -
        stacking lock holders and slots against remember and recall. A caller now
        waits, within its own deadline, on the listing already running. Nothing is
        cached: a finished listing is never served again, so a to-do is never stale.
        """
        identifier = "ingest-list"
        with self._lock:  # reentrant: _submit takes it too
            running = self._ingest_listing
            joined = running is not None and not running.done()
            if not joined:
                pools = [(self._ingest_scope, INGEST_VISIBILITY)]
                running, refusal = self._submit(
                    lambda: self._enumerate_active(pools), record_id=identifier
                )
                self._ingest_listing = running
                if running is None:
                    return self._refused_job(refusal, identifier, "recall")
        return self._await_job(
            running,
            identifier,
            deadline,
            verb="recall",
            code=CODE_ABANDONED_RECALL,
            reap=not joined,
        )

    def _enumerate_ingest(self) -> list[dict[str, Any]]:
        """The worker: every record of the ingest scope, under the store lock. Raises."""
        if self._root_refusal() is not None:
            raise RuntimeError("the store root is refused")
        with continuity._STORE_LOCK:
            return list(
                self._list_fn(
                    data_dir=self._data_dir,
                    scope=INGEST_SCOPE,
                    visibility=INGEST_VISIBILITY,
                    backend=self._backend,
                )
            )
