"""Forgetting of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any

from embodiment import continuity
from embodiment.memory.codes import (
    CODE_ABANDONED_FORGET,
    CODE_CLOSED,
    CODE_FORGET_DEFERRED,
    CODE_SATURATED,
)
from embodiment.memory.common import (
    _CLOSED_REASON,
    _SOURCE_ID_KEYS,
    DEFAULT_WRITE_DEADLINE,
    HEADER_FIELD_LIMIT,
    INGEST_SCOPE,
    INGEST_VISIBILITY,
    PRIVATE,
    _usable_id,
)
from embodiment.memory.helpers import (
    _SATURATED_REASON,
    _deadline_at,
    _degradation,
    _failure_code,
    _left,
    _select_source,
)
from embodiment.memory.results import ForgetResult, IngestForgetResult
from embodiment.memory.tallies import _ArchiveTally
from embodiment.safe_reason import safe_label


class _RoomForget:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    def forget_source(
        self,
        source: str,
        source_id: str,
        *,
        deadline: float = DEFAULT_WRITE_DEADLINE,
    ) -> IngestForgetResult:
        """Archive every ingest record of one source unit (a recording, an issue).

        Matches ``metadata.source == source`` and the source's id key (see
        :data:`_SOURCE_ID_KEYS`) equal to *source_id*, by ENUMERATING the ingest
        scope — never by ranked recall, which would miss records the query does
        not favour. Only the ingest scope is read or touched. Archives, never
        deletes. Never raises.

        *deadline* bounds the WHOLE call, not each step: the enumeration and then
        each archive waits at most what remains of it. When it runs out, the ids
        not reached are reported in ``failed`` as :data:`CODE_INGEST_NOT_ATTEMPTED`
        (``ok`` is false), so a caller retries; the retry re-enumerates, finds the
        done ones ``already_archived`` and continues from the rest.
        """
        key = _SOURCE_ID_KEYS.get(source) if isinstance(source, str) else None
        if key is None or not isinstance(source_id, str) or not source_id.strip():
            return IngestForgetResult(
                ok=False,
                degradations=(
                    _degradation(
                        "forget",
                        continuity.CODE_INVALID_RECORD,
                        "forget_source needs a registered source and a non-empty source id",
                    ),
                ),
            )
        until = _deadline_at(deadline)
        status, value, degradation = self._run_job(
            self._enumerate_ingest,
            f"{safe_label(source)}-enumerate",
            _left(until),
            verb="forget",
            code=CODE_ABANDONED_FORGET,
        )
        if status != "ok":
            return IngestForgetResult(
                ok=False,
                source=source,
                degradations=(degradation,) if degradation is not None else (),
            )
        todo, already = _select_source(value, source, key, source_id)
        outcome = self._archive_ids(todo, until)
        return IngestForgetResult(
            ok=not outcome.failed,
            source=source,
            source_id=source_id,
            matched=len(todo) + len(already),
            archived=outcome.archived,
            already_archived=tuple(already) + outcome.already_archived,
            not_found=outcome.not_found,
            failed=outcome.failed,
            degradations=outcome.degradations,
        )

    def forget_ids(
        self, record_ids: Iterable[Any], *, deadline: float = DEFAULT_WRITE_DEADLINE
    ) -> IngestForgetResult:
        """Archive exact ids in the ingest scope (the surplus a re-distil leaves).

        An id in any other scope is simply not found there. *deadline* bounds
        the whole call, as in :meth:`forget_source`. Never raises.
        """
        try:
            wanted = list(record_ids)
        except Exception as exc:  # noqa: BLE001  # an unreadable list is a degradation
            return IngestForgetResult(
                ok=False,
                degradations=(
                    _degradation("forget", continuity.CODE_INVALID_RECORD, "unreadable ids", exc),
                ),
            )
        usable: list[str] = []
        invalid: list[tuple[str, str]] = []
        for value in wanted:
            identifier = _usable_id(value)
            if identifier is None:
                invalid.append(("(unusable id)", continuity.CODE_INVALID_RECORD))
            elif identifier not in usable:
                usable.append(identifier)
        outcome = self._archive_ids(usable, _deadline_at(deadline))
        return IngestForgetResult(
            ok=not outcome.failed and not invalid,
            matched=len(wanted),
            archived=outcome.archived,
            already_archived=outcome.already_archived,
            not_found=outcome.not_found,
            failed=tuple(invalid) + outcome.failed,
            degradations=outcome.degradations
            + tuple(
                _degradation("forget", continuity.CODE_INVALID_RECORD, "unusable record id")
                for _ in invalid
            ),
        )

    def _archive_ids(self, identifiers: Sequence[str], until: float) -> IngestForgetResult:
        """Archive each id in the ingest scope, one job (one lock hold) apiece.

        *until* is the one deadline (on :func:`_elapsed`) for the whole pass:
        each job waits at most what remains, and once nothing remains the rest
        are reported not attempted.
        """
        tally = _ArchiveTally()
        for position, identifier in enumerate(identifiers):
            left = _left(until)
            if left <= 0:
                tally.out_of_time(identifiers[position:])
                break
            status, value, degradation = self._run_job(
                lambda identifier=identifier: self._archive_one(identifier),
                identifier,
                left,
                verb="forget",
                code=CODE_ABANDONED_FORGET,
            )
            if status != "ok":
                tally.fail([identifier], str(value))
                if degradation is not None:
                    tally.degradations.append(degradation)
                if status in ("refused", "deferred"):
                    tally.fail(identifiers[position + 1 :], str(value))
                    break
            elif getattr(value, "ok", False):
                tally.archived.append(identifier)
            else:
                tally.seam_answer(
                    identifier, self._safe_degradation(getattr(value, "degradation", None))
                )
        return tally.result()

    def _archive_one(self, identifier: str) -> Any:
        """The worker: archive one ingest record and drop its cached vector."""
        refusal = self._root_refusal()
        if refusal is not None:
            return continuity.ArchiveOutcome(ok=False, record_id=None, degradation=refusal)
        outcome = self._archive_fn(
            identifier,
            data_dir=self._data_dir,
            scope=INGEST_SCOPE,
            visibility=INGEST_VISIBILITY,
            backend=self._backend,
        )
        self._tighten_scope(INGEST_SCOPE)
        self._drop_vector_after_archive(identifier, outcome)
        return outcome

    # -- forgetting ---------------------------------------------------------

    def forget(
        self,
        record_id: str,
        *,
        visibility: str = PRIVATE,
        deadline: float = DEFAULT_WRITE_DEADLINE,
    ) -> ForgetResult:
        """Archive one record of this scope in place, bounded by *deadline*.

        Decision 18 (``d8``). Live, Gwen was asked to forget where a key was
        and said she had; nothing had happened. This is the verb that makes
        the claim true — and it **archives, never deletes**: the record stays
        on disk with eidetic's own ``lifecycle="archived"``, which
        :meth:`recall` (through ``continuity.recall``'s default lifecycle
        filter) then never serves.

        The id is **untrusted** — it is what a model said — so it is
        restricted here to :data:`HEADER_LABEL_CHARSET` and
        :data:`HEADER_FIELD_LIMIT` before it goes anywhere near a seam, and it
        is never interpolated raw into a reason. Anything outside that shape is
        refused with ``continuity.CODE_INVALID_RECORD`` without touching the
        store.

        It is a WRITE and follows the write rule: the work goes to the
        executor, only the wait is bounded, and :meth:`close` names it if it is
        still unconfirmed. A miss returns :data:`CODE_FORGET_DEFERRED`; a later
        failure lands as :data:`CODE_ABANDONED_FORGET`. Never raises.
        """
        identifier = _usable_id(record_id)
        if identifier is not None and self._scope == INGEST_SCOPE:
            # The model-facing forget must never reach recordings; forget_ids is
            # the operator's path to the ingest scope.
            identifier = None
        if identifier is None:
            return ForgetResult(
                ok=False,
                record_id=None,
                visibility=visibility,
                code=continuity.CODE_INVALID_RECORD,
                degradation=_degradation(
                    "forget",
                    continuity.CODE_INVALID_RECORD,
                    "unusable record id: not a non-empty label of "
                    f"at most {HEADER_FIELD_LIMIT} characters from the id charset",
                ),
            )

        def work() -> Any:
            refusal = self._root_refusal()
            if refusal is not None:
                return continuity.ArchiveOutcome(ok=False, record_id=None, degradation=refusal)
            outcome = self._archive_fn(
                identifier,
                data_dir=self._data_dir,
                scope=self._scope,
                visibility=visibility,
                backend=self._backend,
            )
            # upsert rewrites the scope file; tighten inside the deadline.
            self._tighten_scope()
            self._drop_vector_after_archive(identifier, outcome)
            return outcome

        future, refusal = self._submit(work, record_id=identifier)
        if future is None:
            code = refusal or CODE_CLOSED
            return ForgetResult(
                ok=False,
                record_id=identifier,
                visibility=visibility,
                code=code,
                degradation=_degradation(
                    "forget",
                    code,
                    f"record {safe_label(identifier)} was NOT archived: "
                    + (_SATURATED_REASON if refusal == CODE_SATURATED else _CLOSED_REASON),
                ),
            )

        try:
            outcome = future.result(timeout=max(0.0, float(deadline)))
        except FutureTimeoutError:
            self._reap_write(
                future, identifier, deadline, verb="forget", code=CODE_ABANDONED_FORGET
            )
            return ForgetResult(
                ok=False,
                record_id=identifier,
                visibility=visibility,
                code=CODE_FORGET_DEFERRED,
                degradation=_degradation(
                    "forget",
                    CODE_FORGET_DEFERRED,
                    f"record {safe_label(identifier)} did not confirm as archived within "
                    f"{deadline}s and is still being archived in the background; a failure "
                    "will be recorded on the abandoned ledger",
                ),
            )
        except Exception as exc:  # noqa: BLE001  # a store failure never reaches the host
            code = _failure_code(exc)
            return ForgetResult(
                ok=False,
                record_id=identifier,
                visibility=visibility,
                code=code,
                degradation=_degradation("forget", code, "the archive seam failed", exc),
            )

        degradation = self._safe_degradation(getattr(outcome, "degradation", None))
        ok = bool(getattr(outcome, "ok", False))
        return ForgetResult(
            ok=ok,
            record_id=identifier,
            visibility=visibility,
            code=None if ok else (getattr(degradation, "code", None) or CODE_CLOSED),
            degradation=degradation,
        )
