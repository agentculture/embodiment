"""The recall and archive side of :mod:`embodiment.continuity`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Optional

from embodiment.continuity.common import (
    CODE_ALREADY_ARCHIVED,
    CODE_INVALID_RECORD,
    CODE_RECORD_NOT_FOUND,
    CODE_REINFORCE_FAILED,
    DEFAULT_ALPHA,
    DEFAULT_BACKEND,
    DEFAULT_MODE,
    DEFAULT_SCOPE,
    DEFAULT_TOP_K,
    DEFAULT_VISIBILITY,
    LIFECYCLE_ARCHIVED,
    _eidetic_signal_strength,
    _EideticRecord,
    _EideticScope,
    _StrPath,
    eidetic_backend_getter,
    eidetic_import_error,
)
from embodiment.continuity.outcomes import ArchiveOutcome, Degradation, RecallOutcome
from embodiment.continuity.support import (
    _error_degradation,
    _import_degradation,
    _malformed_degradation,
    _pinned_store,
    _storage_anchor_degradation,
    _usable_anchor,
)
from embodiment.continuity.write import _reinforce, _visible


def recall(
    query: str,
    *,
    data_dir: Optional[_StrPath] = None,
    scope: str = DEFAULT_SCOPE,
    visibility: str = DEFAULT_VISIBILITY,
    top_k: int = DEFAULT_TOP_K,
    mode: str = DEFAULT_MODE,
    alpha: float = DEFAULT_ALPHA,
    case_sensitive: bool = False,
    filters: Optional[Mapping[str, Any]] = None,
    include_shadowed: bool = False,
    include_archived: bool = False,
    reinforce: bool = True,
    now: Optional[datetime] = None,
    backend: str = DEFAULT_BACKEND,
) -> RecallOutcome:
    """Search the eidetic memory store.

    Same storage-anchor requirement as :func:`remember` (trap #1): *data_dir* is
    required. Returns eidetic's own ``Record.to_dict()`` dicts — the exact shape
    ``eidetic recall --json`` emitted — so consumers of the subprocess adapter
    are unaffected.

    Ranking is entirely eidetic's: *mode*, *alpha* and *case_sensitive* are
    passed through untouched and this module reads no score. Lifecycle
    exclusion and top-k are applied in eidetic's documented CLI order
    (lifecycle filter first, so *top_k* counts only visible records), and the
    freshness ``signal`` is stamped with eidetic's own ``signal_strength``.

    *now* is injectable so a host's recall stays deterministic; it defaults to
    the current UTC time. *reinforce* controls eidetic's passive reinforcement
    (a hit bumps ``recall_count``): a failure there is recorded as
    :data:`CODE_REINFORCE_FAILED` but never costs the caller its records.

    Never raises — see :func:`remember` for the degradation ladder this mirrors.
    """
    anchor = _usable_anchor(data_dir)
    if anchor is None:
        return RecallOutcome(
            ok=False, records=[], degradation=_storage_anchor_degradation("recall")
        )
    if eidetic_import_error() is not None:
        return RecallOutcome(
            ok=False,
            records=[],
            degradation=_import_degradation("eidetic", "recall", eidetic_import_error()),
        )

    moment = now if now is not None else datetime.now(timezone.utc)
    degradation: Optional[Degradation] = None

    try:
        with _pinned_store(anchor):
            store = eidetic_backend_getter()(backend)
            # Fetch unbounded, then apply the lifecycle filter before slicing —
            # eidetic's CLI order, so top_k counts only records the caller may see.
            found = store.search(
                query,
                2**31,
                _EideticScope(scope, visibility),
                dict(filters) if filters else None,
                mode,
                alpha=alpha,
                case_sensitive=case_sensitive,
            )
            if not isinstance(found, Sequence) or any(
                not isinstance(hit, _EideticRecord) for hit in found
            ):
                return RecallOutcome(
                    ok=False,
                    records=[],
                    degradation=_malformed_degradation(
                        "eidetic", "recall", "search did not return eidetic Record objects"
                    ),
                )

            hits = _visible(
                found, include_shadowed=include_shadowed, include_archived=include_archived
            )[:top_k]
            for hit in hits:
                hit.signal = _eidetic_signal_strength(hit, moment)
            records = [hit.to_dict() for hit in hits]

            if reinforce and hits:
                try:
                    _reinforce(store, hits, moment)
                except Exception as exc:  # noqa: BLE001  # a read must survive a failed write-back
                    degradation = _error_degradation(
                        "eidetic", "recall", exc, code=CODE_REINFORCE_FAILED
                    )
    except Exception as exc:  # noqa: BLE001  # a store failure never reaches the host
        return RecallOutcome(
            ok=False, records=[], degradation=_error_degradation("eidetic", "recall", exc)
        )

    return RecallOutcome(ok=True, records=records, degradation=degradation)


def archive(
    record_id: str,
    *,
    data_dir: Optional[_StrPath] = None,
    scope: str = DEFAULT_SCOPE,
    visibility: str = DEFAULT_VISIBILITY,
    backend: str = DEFAULT_BACKEND,
) -> ArchiveOutcome:
    """Mark one record ``archived`` in place. **Never deletes a byte.**

    eidetic's own lifecycle engine (``memory/lifecycle.py``) only ever
    *proposes* a lifecycle change and leaves persisting it to the caller; its
    persist path is the backend's ``upsert`` of the same record with the field
    flipped, which is exactly what this does. The record stays on disk with
    its text, and :func:`recall`'s default lifecycle filter (the CLI's
    documented default, applied here too) stops serving it.

    Only a record in *this* scope **and** *this* visibility is touched — a
    daemon forgetting from its own private store cannot reach a public record
    another agent wrote, however the id is spelled. The lookup goes through the
    backend's enumeration rather than a search, because a search ranks and a
    lookup by id must not depend on a ranker's opinion of the query.

    Same storage-anchor requirement as :func:`remember` (trap #1). Never
    raises: a missing anchor, a missing subsystem, an unknown id, an already
    archived record and a store that fails all degrade to
    ``ArchiveOutcome(ok=False, …)`` with a coded :class:`Degradation`, and the
    reasons are this module's own literals — an id is content, so it is not
    interpolated into one.
    """
    anchor = _usable_anchor(data_dir)
    if anchor is None:
        return ArchiveOutcome(
            ok=False, record_id=None, degradation=_storage_anchor_degradation("archive")
        )
    if eidetic_import_error() is not None:
        return ArchiveOutcome(
            ok=False,
            record_id=None,
            degradation=_import_degradation("eidetic", "archive", eidetic_import_error()),
        )
    if not isinstance(record_id, str) or not record_id.strip():
        return ArchiveOutcome(
            ok=False,
            record_id=None,
            degradation=Degradation(
                subsystem="eidetic",
                stage="archive",
                code=CODE_INVALID_RECORD,
                reason="a record id must be a non-empty string",
            ),
        )

    try:
        with _pinned_store(anchor):
            store = eidetic_backend_getter()(backend)
            found = None
            for candidate in store.all():
                candidate_scope = getattr(candidate, "scope", None)
                if (
                    getattr(candidate, "id", None) == record_id
                    and getattr(candidate_scope, "name", None) == scope
                    and getattr(candidate_scope, "visibility", None) == visibility
                ):
                    found = candidate
                    break
            if found is None:
                return ArchiveOutcome(
                    ok=False,
                    record_id=record_id,
                    degradation=Degradation(
                        subsystem="eidetic",
                        stage="archive",
                        code=CODE_RECORD_NOT_FOUND,
                        reason="no record with that id in this scope and visibility",
                    ),
                )
            if getattr(found, "lifecycle", "active") == LIFECYCLE_ARCHIVED:
                return ArchiveOutcome(
                    ok=False,
                    record_id=record_id,
                    degradation=Degradation(
                        subsystem="eidetic",
                        stage="archive",
                        code=CODE_ALREADY_ARCHIVED,
                        reason="the record is already archived; nothing was written",
                    ),
                )
            found.lifecycle = LIFECYCLE_ARCHIVED
            found.score = None
            found.signal = None
            store.upsert(found)
    except Exception as exc:  # noqa: BLE001  # a store failure never reaches the host
        return ArchiveOutcome(
            ok=False,
            record_id=record_id,
            degradation=_error_degradation("eidetic", "archive", exc),
        )

    return ArchiveOutcome(ok=True, record_id=record_id, degradation=None)
