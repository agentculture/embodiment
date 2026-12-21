"""Job submission and bookkeeping of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory.codes import (
    CODE_ABANDONED_REMEMBER,
    CODE_CLOSED,
    CODE_REMEMBER_DEFERRED,
    CODE_SATURATED,
)
from embodiment.memory.common import _CLOSED_REASON, _MAX_REASON_LEN
from embodiment.memory.helpers import _SATURATED_REASON, _degradation, _failure_code
from embodiment.memory.results import AbandonedDrain
from embodiment.safe_reason import name_fingerprint, safe_label, scrub


class _RoomJobs:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    @property
    def data_dir(self) -> Path:
        """The pinned store location. Absolute, resolved, fixed at construction."""
        return self._data_dir

    @property
    def scope(self) -> str:
        return self._scope

    @property
    def last_recall_mode(self) -> Optional[str]:
        """The mode the last *completed* recall actually ran under.

        ``None`` before any recall, and after one that missed its deadline. See
        the module docstring for how this is derived and what it cannot see.
        """
        return self._last_mode

    @property
    def abandoned(self) -> tuple[Degradation, ...]:
        """Recorded failures of workers that outlived their deadline."""
        return tuple(self._abandoned)

    @property
    def pending(self) -> int:
        """Calls in flight — running or queued — right now.

        A host can read this to tell "memory is degraded because the store is
        stuck" from "memory answered and there was nothing to find", which
        otherwise look identical from a single empty result.

        It counts *work*, not bookkeeping: the slot is released a moment before
        a failed job's degradation reaches :attr:`abandoned`, so code waiting
        for a specific failure to be recorded should watch the ledger rather
        than wait for this to reach zero.
        """
        return self._inflight

    @property
    def abandoned_dropped(self) -> int:
        """How many ledger entries have been evicted since the last drain.

        The ledger is bounded, and a bounded ledger that evicts silently is
        itself the silent degradation constraint C3 forbids. Counting the
        eviction is what keeps the bound honest: the host loses the *detail* of
        the oldest failures, never the *fact* that they happened.
        """
        return self._abandoned_dropped

    def _record_abandoned(self, degradation: Degradation) -> None:
        """Append to the bounded ledger, counting anything it displaces.

        The check and the append are one critical section, which is what makes
        ``len(records) + dropped == appended`` hold when several worker threads
        record failures at once.
        """
        with self._lock:
            if len(self._abandoned) == self._abandoned.maxlen:
                self._abandoned_dropped += 1
            self._abandoned.append(degradation)

    def drain_abandoned(self) -> "AbandonedDrain":
        """Take the ledger and the count of what it had to drop, in one read.

        Returned together, in a frozen :class:`AbandonedDrain`, deliberately:
        a host that has to make a second call to learn it missed records is a
        host that will not make it. Both the entries and the count are reset.
        """
        with self._lock:
            drained = AbandonedDrain(
                records=tuple(self._abandoned), dropped=self._abandoned_dropped
            )
            self._abandoned.clear()
            self._abandoned_dropped = 0
        return drained

    # -- submission ---------------------------------------------------------

    def _submit(
        self, work: Callable[[], Any], *, record_id: Optional[str] = None
    ) -> tuple[Optional["Future[Any]"], Optional[str]]:
        """``(future, refusal_code)`` — reserve an in-flight slot and start *work*.

        Refuses rather than queues once :attr:`pending` reaches the cap. The
        alternative — an unbounded queue — degrades in the one way a presence
        layer must not: invisibly, and worse the longer it goes on, with every
        queued job belonging to a turn that ended minutes ago.

        *record_id* marks the job as a **write** and is what lets
        :meth:`close` name what it could not finish. It is an id, never text.
        """
        with self._lock:
            if self._closed:
                return None, CODE_CLOSED
            if self._inflight >= self._max_inflight:
                return None, CODE_SATURATED
            self._inflight += 1

        def release(done: "Future[Any]") -> None:
            with self._lock:
                self._inflight = max(0, self._inflight - 1)
                self._writes.pop(done, None)
                self._reads.discard(done)

        try:
            future = self._executor.submit(work)
        except Exception as exc:  # noqa: BLE001  # a dead executor never reaches the host
            with self._lock:
                self._inflight = max(0, self._inflight - 1)
                self._record_abandoned(
                    _degradation("submit", CODE_CLOSED, "could not submit work", exc)
                )
            return None, CODE_CLOSED

        with self._lock:
            if record_id is None:
                self._reads.add(future)
            else:
                self._writes[future] = record_id
        future.add_done_callback(release)
        return future, None

    def _reap_write(
        self,
        future: "Future[Any]",
        identifier: str,
        deadline: float,
        *,
        verb: str = "write",
        code: str = CODE_ABANDONED_REMEMBER,
    ) -> None:
        """Record a deferred write that turns out to fail.

        This is what makes "deferred" different from "dropped". The caller has
        already been told the write was not confirmed; if it then fails outright
        — or the seam returns a degraded outcome — that fact lands on the
        bounded ledger naming the record id, so a host draining the ledger can
        tell exactly which heard line never made it.
        """

        def reap(done: "Future[Any]") -> None:
            # The exception is described ONCE, by ``_degradation`` below.
            # This reason used to embed ``describe_exception(error)`` as well,
            # so two descriptions competed for one 500-char field and the
            # second was the one that got truncated.
            label = safe_label(identifier)
            reason: Optional[str] = None
            error: Optional[BaseException] = None
            try:
                error = done.exception()
                if error is not None:
                    reason = f"deferred {verb} of {label} failed after {deadline}s"
                elif not getattr(done.result(), "ok", False):
                    reason = f"deferred {verb} of {label} was not stored by the seam"
            except Exception as exc:  # noqa: BLE001  # a cancelled future has no result
                error = exc
                reason = f"deferred {verb} of {label} could not be read back"
            if reason is None:
                return
            with self._lock:
                self._record_abandoned(_degradation(verb, code, reason, error))

        future.add_done_callback(reap)

    #: continuity codes whose ``reason`` this module KNOWS is a fixed literal
    #: that ``continuity.py`` wrote itself. Everything else is treated as
    #: exception-derived and withheld.
    #: Reduced from three to one after review read continuity's source instead
    #: of trusting this list. ``import-failed`` builds
    #: ``f"{subsystem} could not be imported: {error}"`` where ``error`` is
    #: ``f"{type(exc).__name__}: {exc}"`` — an ImportError's message, which
    #: routinely carries a path — and ``domain-unavailable`` interpolates
    #: domain names out of the report payload. Both were being copied into the
    #: ledger unwithheld. ``no-storage-anchor`` is the only one whose reason is
    #: a fixed literal, and ``tests/test_memory.py`` pins that against
    #: continuity's AST rather than against this comment: a code whose reason
    #: gains an f-string fails the suite.
    _LITERAL_REASON_CODES = frozenset(
        {
            continuity.CODE_NO_STORAGE_ANCHOR,
            continuity.CODE_RECORD_NOT_FOUND,
            continuity.CODE_ALREADY_ARCHIVED,
        }
    )

    def _safe_degradation(self, degradation: Optional[Degradation]) -> Optional[Degradation]:
        """Re-wrap a degradation that arrived from ``continuity``.

        ``continuity._error_degradation`` builds its ``reason`` as ``str(exc)``,
        and ``continuity.py`` is outside this task's edit surface — so a
        degradation crossing that seam can carry the heard line in its reason
        and this module cannot fix it at the source. Passing it through
        unchanged would make every promise above false for the one path that
        matters most: the real store failing on real speech.

        So it is re-wrapped, and the rule **fails closed**. Only codes this
        module knows are built from a fixed literal keep their text; every
        other code — including any continuity adds in future — has its reason
        withheld and replaced with the code, the exception class name, the
        withheld length and a fingerprint. That is deliberately the
        conservative direction: a new continuity code arriving here costs a
        reason nobody can read, not a leak nobody notices.

        **What this cannot guarantee.** Text ``continuity`` itself logs, emits
        or raises never passes through here — this bounds only what crosses
        back into ``RoomMemory``. A reason continuity builds from a literal is
        still trusted on this module's say-so, so if continuity ever
        interpolates into one of the three codes below, that text would survive.
        ``tests/test_memory.py`` pins the list; closing it properly needs the
        fix in ``continuity.py``, which this task may not touch.
        """
        if degradation is None:
            return None
        try:
            code = str(getattr(degradation, "code", "") or "")
            exception = getattr(degradation, "exception", None)
            reason = str(getattr(degradation, "reason", "") or "")
        except Exception:  # noqa: BLE001  # an unreadable degradation still degrades
            return _degradation("continuity", continuity.CODE_MALFORMED_RESULT, "unreadable")

        if code in self._LITERAL_REASON_CODES:
            return Degradation(
                subsystem=getattr(degradation, "subsystem", "eidetic"),
                stage=getattr(degradation, "stage", "unknown"),
                code=code,
                reason=scrub(reason)[:_MAX_REASON_LEN],
                exception=None if exception is None else safe_label(exception),
            )

        return Degradation(
            subsystem=getattr(degradation, "subsystem", "eidetic"),
            stage=getattr(degradation, "stage", "unknown"),
            code=code,
            reason=(
                f"{safe_label(code)} from the continuity seam "
                f"({safe_label(exception) if exception else 'no exception'}); "
                f"reason withheld ({len(reason)} chars, fp:{name_fingerprint(reason)})"
            )[:_MAX_REASON_LEN],
            exception=None if exception is None else safe_label(exception),
        )

    def _build(
        self,
        text: str,
        record_id: Optional[str],
        record_type: str,
        metadata: Optional[Mapping[str, Any]],
        added_by: Optional[str],
        moment: datetime,
    ) -> dict[str, Any]:
        """Shape one eidetic record. Raises on text this layer cannot store."""
        if not isinstance(text, str):
            raise TypeError(f"text must be a str, got {type(text).__name__}")
        if not text.strip():
            raise ValueError("text is empty")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        return {
            "id": record_id or f"{self._scope}-{digest}",
            "text": text,
            "type": record_type,
            "created": moment.isoformat(),
            "metadata": dict(metadata) if metadata else {},
            "added_by": added_by if added_by is not None else self._added_by,
        }

    # -- ingest: the write side of the second scope ----------------------------

    def _run_job(
        self, work: Callable[[], Any], identifier: str, deadline: float, *, verb: str, code: str
    ) -> tuple[str, Any, Optional[Degradation]]:
        """``(status, value, degradation)`` for one bounded executor job.

        *status* is ``ok``, ``refused`` (saturated or closed: nothing ran),
        ``deferred`` (still running; a later failure lands on the abandoned
        ledger under *code*) or ``error`` (the worker raised). Never raises.
        """
        future, refusal = self._submit(work, record_id=identifier)
        if future is None:
            return self._refused_job(refusal, identifier, verb)
        return self._await_job(future, identifier, deadline, verb=verb, code=code)

    @staticmethod
    def _refused_job(
        refusal: Optional[str], identifier: str, verb: str
    ) -> tuple[str, Any, Optional[Degradation]]:
        """:meth:`_run_job`'s answer when nothing was submitted (saturated or closed)."""
        why = refusal or CODE_CLOSED
        return (
            "refused",
            why,
            _degradation(
                verb,
                why,
                f"{verb} of {safe_label(identifier)} was NOT done: "
                + (_SATURATED_REASON if refusal == CODE_SATURATED else _CLOSED_REASON),
            ),
        )

    def _await_job(
        self,
        future: "Future[Any]",
        identifier: str,
        deadline: float,
        *,
        verb: str,
        code: str,
        reap: bool = True,
    ) -> tuple[str, Any, Optional[Degradation]]:
        """Wait for a submitted job: :meth:`_run_job`'s statuses. *reap* False is a
        caller that JOINED a job another caller already reaps on its own timeout."""
        try:
            return "ok", future.result(timeout=max(0.0, float(deadline))), None
        except FutureTimeoutError:
            if reap:
                self._reap_write(future, identifier, deadline, verb=verb, code=code)
            return (
                "deferred",
                CODE_REMEMBER_DEFERRED,
                _degradation(
                    verb,
                    CODE_REMEMBER_DEFERRED,
                    f"{verb} of {safe_label(identifier)} did not confirm within {deadline}s and "
                    "is still running in the background; a failure will be recorded on the "
                    "abandoned ledger",
                ),
            )
        except Exception as exc:  # noqa: BLE001  # a store failure never reaches the host
            failure = _failure_code(exc)
            return "error", failure, _degradation(verb, failure, f"the {verb} seam failed", exc)
