"""The write side of :mod:`embodiment.continuity`."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Optional

from embodiment.continuity.common import (
    CODE_INVALID_RECORD,
    DEFAULT_BACKEND,
    DEFAULT_SCOPE,
    DEFAULT_VISIBILITY,
    _EideticRecord,
    _StrPath,
    eidetic_backend_getter,
    eidetic_import_error,
)
from embodiment.continuity.outcomes import RememberOutcome
from embodiment.continuity.support import (
    _error_degradation,
    _import_degradation,
    _pinned_store,
    _storage_anchor_degradation,
    _usable_anchor,
)

# ---------------------------------------------------------------------------
# eidetic seam — remember / recall
# ---------------------------------------------------------------------------


def _build_record(
    record: Mapping[str, Any],
    *,
    scope: str,
    visibility: str,
    added_by: Optional[str],
) -> Any:
    """Shape *record* into an eidetic ``Record``, or raise ``ValueError``.

    Deliberately thin. Validation mirrors eidetic's own ``remember`` CLI
    (``id``/``text``/``type`` required; a caller-supplied ``score`` is dropped
    because score is a recall-time artefact, never stored), and construction
    delegates to eidetic's own ``Record.from_dict`` so every remaining field —
    ``metadata``, ``links``, ``supersedes``, ``lifecycle``, ``recall_count`` —
    round-trips through eidetic's deserialiser rather than a copy of it here.
    """
    if not isinstance(record, Mapping):
        raise ValueError(f"record must be a mapping, got {type(record).__name__}")

    data = dict(record)
    missing = [key for key in ("id", "text", "type") if key not in data]
    if missing:
        raise ValueError(f"record missing required key(s): {', '.join(missing)}")

    data.pop("score", None)

    if "scope" in data:
        inline = data["scope"]
        if not isinstance(inline, Mapping) or "name" not in inline or "visibility" not in inline:
            raise ValueError(
                "record 'scope' must be an object with 'name' and 'visibility'; "
                "omit it to use the scope/visibility arguments instead"
            )
        data["scope"] = dict(inline)
    else:
        data["scope"] = {"name": scope, "visibility": visibility}

    data.setdefault("hash", "")
    data.setdefault("metadata", {})
    data.setdefault("created", datetime.now(timezone.utc).isoformat())
    data.setdefault("added_by", added_by)

    built = _EideticRecord.from_dict(data)
    built.score = None
    return built


def remember(
    record: Mapping[str, Any],
    *,
    data_dir: Optional[_StrPath] = None,
    scope: str = DEFAULT_SCOPE,
    visibility: str = DEFAULT_VISIBILITY,
    added_by: Optional[str] = None,
    backend: str = DEFAULT_BACKEND,
) -> RememberOutcome:
    """Ingest *record* into the eidetic memory store.

    *record* is shaped per eidetic's own contract (``id``, ``text``, ``type``
    required; ``metadata``, ``links``, ``supersedes``, ``lifecycle`` and an
    inline ``scope`` optional). This seam shapes no records of its own — it
    validates, fills the same defaults eidetic's CLI would, and hands the result
    to eidetic's ``Record.from_dict``.

    *data_dir* is **required** (trap #1). Passing nothing degrades to
    :data:`CODE_NO_STORAGE_ANCHOR` without touching eidetic at all. That check
    runs *before* the import check on purpose: it is the safety-critical
    refusal and must fire identically whether or not eidetic is installed.

    Never raises: a missing subsystem, an invalid record, or a store that
    raises all degrade to ``RememberOutcome(ok=False, …)`` with a
    :class:`Degradation` attached.
    """
    anchor = _usable_anchor(data_dir)
    if anchor is None:
        return RememberOutcome(
            ok=False, record_id=None, degradation=_storage_anchor_degradation("remember")
        )
    if eidetic_import_error() is not None:
        return RememberOutcome(
            ok=False,
            record_id=None,
            degradation=_import_degradation("eidetic", "remember", eidetic_import_error()),
        )

    try:
        built = _build_record(record, scope=scope, visibility=visibility, added_by=added_by)
    except (ValueError, TypeError, KeyError) as exc:
        return RememberOutcome(
            ok=False,
            record_id=None,
            degradation=_error_degradation("eidetic", "remember", exc, code=CODE_INVALID_RECORD),
        )

    try:
        with _pinned_store(anchor):
            eidetic_backend_getter()(backend).upsert(built)
    except Exception as exc:  # noqa: BLE001  # a store failure never reaches the host
        return RememberOutcome(
            ok=False, record_id=None, degradation=_error_degradation("eidetic", "remember", exc)
        )

    return RememberOutcome(ok=True, record_id=built.id, degradation=None, raw=built.to_dict())


def _visible(records: Sequence[Any], *, include_shadowed: bool, include_archived: bool) -> list:
    """Drop shadowed/archived records unless the caller asked for them.

    Mirrors ``eidetic recall``'s own default (both are hidden without an
    explicit flag) and reads eidetic's own ``lifecycle`` vocabulary — no
    lifecycle policy is defined here, only the CLI's documented default applied
    to the field eidetic already owns.
    """
    kept = []
    for record in records:
        lifecycle = getattr(record, "lifecycle", "active")
        if lifecycle == "shadowed" and not include_shadowed:
            continue
        if lifecycle == "archived" and not include_archived:
            continue
        kept.append(record)
    return kept


def _reinforce(backend: Any, hits: Sequence[Any], now: datetime) -> None:
    """Passively reinforce *hits* — eidetic's documented recall behaviour.

    Bumps ``recall_count``/``last_recall`` on **copies**, so the dicts already
    handed back to the caller keep their query-time (pre-bump) state, exactly
    as ``eidetic recall`` does. Query-time fields are cleared on the copy so
    reinforcement writes durable state only.
    """
    now_iso = now.isoformat()
    for hit in hits:
        bumped = copy.copy(hit)
        bumped.recall_count = hit.recall_count + 1
        bumped.last_recall = now_iso
        bumped.score = None
        bumped.signal = None
        backend.upsert(bumped)
