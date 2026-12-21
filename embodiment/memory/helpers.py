"""The module-level helpers of :mod:`embodiment.memory`."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import BrokenExecutor, Future
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.continuity.common import eidetic_backend_getter, eidetic_import_error
from embodiment.memory.codes import CODE_CLOSED
from embodiment.memory.common import _MAX_REASON_LEN, DOCUMENT_PROMPT, _StrPath, _usable_id
from embodiment.safe_reason import describe_exception, mentions_shutdown, safe_label
from embodiment.vectors import EMBED_ROLE, VectorCache


def _degradation(
    stage: str, code: str, reason: str, exc: Optional[BaseException] = None
) -> Degradation:
    """Build one degradation. *reason* is THIS module's own text, never a message.

    The distinction is the whole point of wave-1 lesson 5. A literal this
    module wrote is safe by inspection; an exception's message is the
    *dependency's* text and quotes its input — a store raising
    ``f"could not write {record}"`` puts the heard line itself into the record
    that is supposed to be speech-free. So *reason* is a fixed literal and
    anything the exception contributes goes through
    :func:`~embodiment.safe_reason.describe_exception`, which never reads the
    message.
    """
    described = "" if exc is None else f" [{describe_exception(exc)}]"
    return Degradation(
        subsystem="eidetic",
        stage=stage,
        code=code,
        reason=f"{reason}{described}"[:_MAX_REASON_LEN],
        exception=None if exc is None else safe_label(type(exc).__name__),
    )


def _settled(future: "Future[Any]") -> Optional[bool]:
    """``True`` landed, ``False`` resolved badly, ``None`` still in flight.

    Three states, not two, because "did not land" and "has not landed yet" are
    different facts about a heard line and a host acts differently on each.
    """
    if not future.done():
        return None
    try:
        if future.exception() is not None:
            return False
        return bool(getattr(future.result(), "ok", False))
    except Exception:  # noqa: BLE001  # a future we cannot read is not one that landed
        return False


def _failure_code(exc: BaseException) -> str:
    """Which degradation code a worker's exception deserves.

    A host has to be able to tell **"I shut this down"** from **"it broke"** —
    the first is its own doing and needs no investigation, the second is a fault.
    A dead or shutting-down pool raises :class:`BrokenExecutor` (or a plain
    ``RuntimeError`` naming shutdown, which is what ``Executor.submit`` uses),
    and reporting either as a generic subsystem error would send someone looking
    for a store fault that never happened.
    """
    if isinstance(exc, BrokenExecutor):
        return CODE_CLOSED
    if isinstance(exc, RuntimeError) and mentions_shutdown(exc):
        return CODE_CLOSED
    return continuity.CODE_SUBSYSTEM_ERROR


# ---------------------------------------------------------------------------
# the embed probe
# ---------------------------------------------------------------------------


def default_embed_probe() -> bool:
    """Ask eidetic's own embed client whether the endpoint is answering.

    ``EmbedClient.embed_detect`` returns ``(vectors, online)`` and is eidetic's
    public surface for exactly this question — it is what ``scoring`` itself
    reads before deciding whether a vector score means anything. A failure to
    even construct the client reads as offline, which is the conservative
    answer: it demotes the recall to the lexical fast path and records why.

    Imported lazily so that importing this module costs nothing beyond what
    :mod:`embodiment.continuity` already costs.
    """
    from eidetic.memory.embed import EmbedClient

    return bool(EmbedClient().embed_detect(["embodiment memory probe"])[1])


# ---------------------------------------------------------------------------
# cached-vector scoring (t12)
# ---------------------------------------------------------------------------


def vector_model_tag(model: str = EMBED_ROLE) -> str:
    """The cache's model tag: the embedder role AND the document prompt."""
    return f"{model}|{DOCUMENT_PROMPT}"


def vector_cache_for(directory: _StrPath, model: str = EMBED_ROLE) -> VectorCache:
    """The :class:`~embodiment.vectors.VectorCache` semantic recall expects."""
    return VectorCache(directory, model=vector_model_tag(model))


#: Why a call was refused when the in-flight bound is full.
_SATURATED_REASON = "every in-flight memory slot is occupied"


def _cosine(left: Sequence[float], right: Sequence[float]) -> Optional[float]:
    """Cosine similarity, or ``None`` when the vectors cannot be compared."""
    if len(left) != len(right) or not left:
        return None
    dot = sum(a * b for a, b in zip(left, right))
    norm = (sum(a * a for a in left) * sum(b * b for b in right)) ** 0.5
    if norm <= 0.0:
        return None
    return dot / norm


def _reinforce_records(*, data_dir: Any, backend: str, ids: Sequence[str]) -> None:
    """Passively reinforce the records named by *ids*, as ``continuity.recall`` does.

    Semantic recall ranks outside eidetic, so it reinforces its own hits the
    same way eidetic's recall would (``continuity._reinforce``). Raises on
    failure; the caller records it.
    """
    wanted = set(ids)
    if not wanted:
        return
    with continuity._pinned_store(data_dir):
        store = eidetic_backend_getter()(backend)
        hits = [record for record in store.all() if getattr(record, "id", None) in wanted]
        continuity._reinforce(store, hits, datetime.now(timezone.utc))


@dataclass(frozen=True)
class _SemanticOutcome:
    """What one semantic job hands :meth:`RoomMemory.recall` (RecallOutcome's shape + relevance)."""

    ok: bool
    records: list[dict[str, Any]]
    degradation: Optional[Degradation] = None
    relevance: Optional[float] = None


def _elapsed() -> float:
    """Seconds on a clock that does not jump with wall time (``times(2)`` on Linux).

    ``os`` rather than ``time`` because this module's import roots are pinned
    by a contract test. Two readers: the backfill's per-tick budget (through
    the injectable ``clock``), and the one total deadline of a forget
    (:func:`_deadline_at`), which bounds real waits and so reads this directly.
    """
    return float(os.times().elapsed)


def _deadline_at(deadline: Any) -> float:
    """The :func:`_elapsed` instant *deadline* seconds from now (a bad value is now)."""
    try:
        budget = max(0.0, float(deadline))
    except (TypeError, ValueError):
        budget = 0.0
    return _elapsed() + budget


def _left(until: float) -> float:
    """Seconds remaining before *until*, never negative."""
    return max(0.0, until - _elapsed())


def _hash_clash(existing: Iterable[Any], digest: str, record_id: Any) -> Optional[str]:
    """The id of another stored record whose text hash is *digest*, if any."""
    return next(
        (
            str(item.get("id"))
            for item in existing
            if item.get("hash") == digest and item.get("id") != record_id
        ),
        None,
    )


def _spawn_daemon_thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="embodiment-backfill", daemon=True).start()


def _is_active(record: Mapping[str, Any]) -> bool:
    return record.get("lifecycle", "active") in (None, "active")


# ---------------------------------------------------------------------------
# RoomMemory
# ---------------------------------------------------------------------------


def _enumerate_scope(
    *, data_dir: Any, scope: str, visibility: str, backend: str
) -> list[dict[str, Any]]:
    """Every stored record of one scope and visibility, as dicts. Raises on failure.

    ``continuity`` has no enumeration verb (``archive`` walks ``store.all()``
    privately), and forgetting by source must not depend on a ranker's opinion
    of a query, so this walks ``store.all()`` the same way, under the same pin.
    The caller (a worker) turns a raise into a recorded degradation.
    """
    anchor = continuity._usable_anchor(data_dir)
    if anchor is None:
        raise ValueError("no usable storage anchor")
    if eidetic_import_error() is not None:
        raise RuntimeError("eidetic is not importable")
    with continuity._pinned_store(anchor):
        store = eidetic_backend_getter()(backend)
        found = []
        for candidate in store.all():
            where = getattr(candidate, "scope", None)
            if getattr(where, "name", None) == scope and getattr(where, "visibility", None) == (
                visibility
            ):
                found.append(candidate.to_dict())
        return found


def _shown_id(raw: Any) -> str:
    """A record's usable id for a report, or a fixed placeholder. Never raises."""
    shown = _usable_id(raw.get("id")) if isinstance(raw, Mapping) else None
    return shown or "(unusable id)"


def _select_source(
    rows: Iterable[Any], source: str, key: str, source_id: str
) -> tuple[list[str], list[str]]:
    """``(to archive, already archived)``: the ids of one source unit among *rows*."""
    todo: list[str] = []
    already: list[str] = []
    for item in rows:
        meta = item.get("metadata") if isinstance(item, Mapping) else None
        if not isinstance(meta, Mapping):
            continue
        if meta.get("source") != source or meta.get(key) != source_id:
            continue
        if item.get("lifecycle") == continuity.LIFECYCLE_ARCHIVED:
            already.append(str(item.get("id")))
        else:
            todo.append(str(item.get("id")))
    return todo, already
