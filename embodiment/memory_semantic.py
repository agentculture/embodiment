"""Semantic recall and backfill of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory_codes import (
    CODE_BACKFILL_FAILED,
    CODE_BACKFILL_OFFLINE,
    CODE_VECTOR_DROP_FAILED,
)
from embodiment.memory_common import (
    DEFAULT_BACKFILL_BATCH,
    DEFAULT_BACKFILL_BUDGET,
    DEFAULT_BACKFILL_BUSY_INTERVAL,
    DEFAULT_BACKFILL_IDLE_INTERVAL,
    DOCUMENT_PROMPT,
    INGEST_VISIBILITY,
    PRIVATE,
    PUBLIC,
    QUERY_PROMPT,
)
from embodiment.memory_helpers import (
    _cosine,
    _degradation,
    _failure_code,
    _is_active,
    _SemanticOutcome,
)
from embodiment.safe_reason import describe_exception


class _RoomSemantic:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    def _candidate_pools(self, visibility: str) -> list[tuple[str, str]]:
        """Which (scope, visibility) pools a query may be served from.

        A private query sees this room's private and public records; a public
        query only its public ones (eidetic's ``can_serve`` within this scope).
        The ingest scope is read whenever it is configured, as the keyword
        path's :meth:`_merge_ingest` does. A foreign scope's public records —
        which eidetic would serve — are never enumerated: this store is
        pinned and private, so none are expected, and none are scored.
        """
        pools = [(self._scope, PUBLIC)]
        if visibility == PRIVATE:
            pools.insert(0, (self._scope, PRIVATE))
        if self._ingest_scope is not None and (self._ingest_scope, INGEST_VISIBILITY) not in pools:
            pools.append((self._ingest_scope, INGEST_VISIBILITY))
        return pools

    def _enumerate_active(self, pools: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
        """Every active record of *pools*, deduplicated by id. Raises on failure."""
        found: list[dict[str, Any]] = []
        seen: set[str] = set()
        with continuity._STORE_LOCK:
            for scope, visibility in pools:
                for item in self._list_fn(
                    data_dir=self._data_dir,
                    scope=scope,
                    visibility=visibility,
                    backend=self._backend,
                ):
                    if not isinstance(item, Mapping) or not _is_active(item):
                        continue
                    identifier = item.get("id")
                    text = item.get("text")
                    if not isinstance(identifier, str) or not isinstance(text, str):
                        continue
                    if identifier in seen:
                        continue
                    seen.add(identifier)
                    found.append(dict(item))
        return found

    def _semantic_work(
        self,
        query: str,
        top_k: int,
        visibility: str,
        reinforce: bool,
        degradations: list[Degradation],
    ) -> Optional[_SemanticOutcome]:
        """Score cached vectors against ONE query embed; ``None`` means demoted.

        No probe: the embedder's online state is the outcome of its last real
        call (``EmbedderClient.state()``), refreshed in the background by
        ``maybe_reprobe``. A known-offline embedder is not called at all. A
        candidate without a cached vector is skipped and counted — never
        embedded here; the backfill embeds it off the recall path.
        """
        vector = self._embed_query(query, degradations)
        if vector is None:
            return None
        try:
            candidates = self._enumerate_active(self._candidate_pools(visibility))
        except Exception as exc:  # noqa: BLE001  # a store failure is a degradation
            return _SemanticOutcome(
                ok=False,
                records=[],
                degradation=_degradation(
                    "recall", _failure_code(exc), "enumerating recall candidates failed", exc
                ),
            )

        hits, relevance = self._score_candidates(vector, candidates, top_k)
        degradation = self._reinforce_hits(hits, visibility) if reinforce and hits else None
        return _SemanticOutcome(ok=True, records=hits, degradation=degradation, relevance=relevance)

    def _embed_query(self, query: str, degradations: list[Degradation]) -> Optional[list[float]]:
        """The query's vector from ONE embed, or ``None`` with the demotion recorded."""
        if not self._semantic_ready:
            self._demote(degradations, "no embedder or vector cache is configured")
            return None
        self._count("recalls")
        if self._embedder_state().get("online") is False:
            self._reprobe()
            self._demote(degradations, "the embedder was offline at its last call")
            return None
        self._count("query_embeds")
        try:
            embedded = self._embedder.embed(query, prompt=QUERY_PROMPT)
        except Exception as exc:  # noqa: BLE001  # the client never raises; a fake might
            self._demote(degradations, f"the query embed failed [{describe_exception(exc)}]")
            return None
        vector = getattr(embedded, "vector", None)
        if not getattr(embedded, "online", False) or not vector:
            self._reprobe()
            self._demote(degradations, "the embedder did not answer the query embed")
            return None
        return vector

    def _score_candidates(
        self, vector: list[float], candidates: Sequence[dict[str, Any]], top_k: int
    ) -> tuple[list[dict[str, Any]], Optional[float]]:
        """``(hits at or above the threshold, best first; best similarity scored)``."""
        scored: list[tuple[float, dict[str, Any]]] = []
        uncached = 0
        for record in candidates:
            cached = self._vector_cache.get(record["text"])
            similarity = None if cached is None else _cosine(vector, cached)
            if similarity is None:
                uncached += 1
                continue
            scored.append((similarity, record))
        relevance = max((score for score, _ in scored), default=None)
        kept = [(score, record) for score, record in scored if score >= self._threshold]
        kept.sort(key=lambda pair: pair[0], reverse=True)
        hits = []
        for score, record in kept[: max(0, int(top_k))]:
            record["score"] = score
            hits.append(record)
        with self._lock:
            self._semantic["cached_hits"] += len(scored)
            self._semantic["uncached_skipped"] += uncached
            self._semantic["below_threshold"] += len(scored) - len(kept)
            self._semantic["returned"] += len(hits)
        return hits, relevance

    def _reinforce_hits(
        self, hits: Sequence[dict[str, Any]], visibility: str
    ) -> Optional[Degradation]:
        """Write back the semantic hits' recall; a failure is returned, never raised."""
        try:
            self._reinforce_fn(
                data_dir=self._data_dir,
                backend=self._backend,
                ids=[record["id"] for record in hits],
            )
            for scope in dict.fromkeys(s for s, _ in self._candidate_pools(visibility)):
                self._tighten_scope(scope)
        except Exception as exc:  # noqa: BLE001  # a read survives a failed write-back
            return _degradation(
                "recall",
                continuity.CODE_REINFORCE_FAILED,
                "reinforcing semantic hits failed",
                exc,
            )
        return None

    # -- the background backfill (t12) ---------------------------------------

    def backfill_tick(
        self,
        *,
        max_records: int = DEFAULT_BACKFILL_BATCH,
        budget: float = DEFAULT_BACKFILL_BUDGET,
    ) -> dict[str, Any]:
        """Embed up to *max_records* uncached active records, within *budget* seconds.

        One bounded step of the backfill; :meth:`start_backfill` runs it in the
        background. Embeds with :data:`DOCUMENT_PROMPT` and caches each vector
        with its record id (so a forget can drop it). Stops at the first
        offline answer, and does not call a known-offline embedder at all
        (asking for a background re-probe instead). Never raises.
        """
        report: dict[str, Any] = {"embedded": 0, "remaining": None, "offline": False}
        if not self._semantic_ready or self._closed or self._root_refusal() is not None:
            return report
        with self._lock:
            self._backfill["ticks"] += 1
        if self._embedder_state().get("online") is False:
            self._reprobe()
            report["offline"] = True
            self._note_backfill_offline()
            return report
        try:
            todo = self._backfill_todo()
            self._backfill_embed(todo[: max(0, int(max_records))], budget, report)
            if not report["offline"]:
                self._backfill_offline = False
            report["remaining"] = len(todo) - report["embedded"]
        except Exception as exc:  # noqa: BLE001  # a tick never raises; it records
            with self._lock:
                self._backfill["failed"] += 1
            self._record_abandoned(
                _degradation("backfill", CODE_BACKFILL_FAILED, "a backfill tick failed", exc)
            )
        with self._lock:
            self._backfill["embedded"] += report["embedded"]
            if report["remaining"] is not None:
                self._backfill["remaining"] = report["remaining"]
            if report["offline"]:
                self._backfill["offline_ticks"] += 1
        return report

    def _backfill_todo(self) -> list[dict[str, Any]]:
        """Active records with no cached vector, one per distinct text. Raises on failure."""
        todo: list[dict[str, Any]] = []
        texts: set[str] = set()
        for record in self._enumerate_active(self._candidate_pools(PRIVATE)):
            text = record["text"]
            if text in texts or self._vector_cache.get(text) is not None:
                continue
            texts.add(text)
            todo.append(record)
        return todo

    def _backfill_embed(
        self, records: Sequence[dict[str, Any]], budget: float, report: dict[str, Any]
    ) -> None:
        """Embed *records* within *budget*; the cache file is written ONCE, at the end.

        Saving per vector rewrote the whole cache file each time (O(N^2) bytes
        for a backfill of N). The vectors gathered so far are saved even when
        the tick stops early or an embed raises.
        """
        batch: list[tuple[str, list[float], Optional[str]]] = []
        started = self._clock()
        try:
            for record in records:
                if self._backfill_stop.is_set() and self._backfill_running:
                    break
                if self._clock() - started >= budget:
                    break
                result = self._embedder.embed(record["text"], prompt=DOCUMENT_PROMPT)
                vector = getattr(result, "vector", None)
                if not getattr(result, "online", False) or not vector:
                    report["offline"] = True
                    self._note_backfill_offline()
                    break
                batch.append((record["text"], vector, record["id"]))
                report["embedded"] += 1
        finally:
            if batch:
                self._vector_cache.put_many(batch)

    def _wake_backfill(self) -> None:
        """Ask the running backfill for a tick now (a write changed a record's text).

        Cheap and never raises; a no-op with no backfill running. The embed
        happens in the backfill thread, never in the write.
        """
        try:
            with self._lock:
                if not self._backfill_running or self._closed:
                    return
                self._backfill["write_wakes"] += 1
            self._backfill_wake.set()
        except Exception as exc:  # noqa: BLE001  # best-effort; recorded, the idle tick still comes
            self._record_abandoned(
                _degradation(
                    "backfill", CODE_BACKFILL_FAILED, "a write could not wake the backfill", exc
                )
            )

    def _note_backfill_offline(self) -> None:
        """Record the backfill's embedder going offline once per transition (C3)."""
        with self._lock:
            if self._backfill_offline:
                return
            self._backfill_offline = True
        self._record_abandoned(
            _degradation(
                "backfill",
                CODE_BACKFILL_OFFLINE,
                f"the embedder (role {self._embedder_role()!r}) did not answer; uncached "
                "records stay unscored by semantic recall until it does",
            )
        )

    def start_backfill(
        self,
        *,
        max_records: int = DEFAULT_BACKFILL_BATCH,
        budget: float = DEFAULT_BACKFILL_BUDGET,
        busy_interval: float = DEFAULT_BACKFILL_BUSY_INTERVAL,
        idle_interval: float = DEFAULT_BACKFILL_IDLE_INTERVAL,
    ) -> bool:
        """Run :meth:`backfill_tick` in the background until stopped or closed.

        ``True`` when a backfill was started; ``False`` when one is already
        running, semantic recall is not configured, or the layer is closed.
        Never on the recall path, never through the recall executor.
        """
        with self._lock:
            if self._backfill_running or self._closed or not self._semantic_ready:
                return False
            self._backfill_running = True
            self._backfill_stop.clear()
            self._backfill_done.clear()

        def loop() -> None:
            try:
                while not self._backfill_stop.is_set() and not self._closed:
                    # Cleared before the tick: a write during it sets it again.
                    self._backfill_wake.clear()
                    report = self.backfill_tick(max_records=max_records, budget=budget)
                    busy = bool(report.get("remaining")) and not report.get("offline")
                    if self._backfill_wake.is_set():
                        continue
                    # Stop and wake share one wait: stop sets both, a write only wakes.
                    self._backfill_wake.wait(busy_interval if busy else idle_interval)
            finally:
                with self._lock:
                    self._backfill_running = False
                self._backfill_done.set()

        try:
            self._spawn(loop)
        except Exception as exc:  # noqa: BLE001  # a thread that cannot start is recorded
            with self._lock:
                self._backfill_running = False
            self._backfill_done.set()
            self._record_abandoned(
                _degradation("backfill", CODE_BACKFILL_FAILED, "the backfill did not start", exc)
            )
            return False
        return True

    def stop_backfill(self, deadline: float = 1.0) -> bool:
        """Ask the backfill to stop; ``True`` once it has (within *deadline*)."""
        self._backfill_stop.set()
        self._backfill_wake.set()
        return self._backfill_done.wait(timeout=max(0.0, float(deadline)))

    def _drop_vector_after_archive(self, identifier: str, outcome: Any) -> None:
        """Drop *identifier*'s cached vector once its record is archived (or was)."""
        if self._vector_cache is None:
            return
        archived = bool(getattr(outcome, "ok", False))
        if not archived:
            code = getattr(getattr(outcome, "degradation", None), "code", None)
            archived = code == continuity.CODE_ALREADY_ARCHIVED
        if not archived:
            return
        try:
            dropped = int(self._vector_cache.drop(identifier))
        except Exception as exc:  # noqa: BLE001  # a failed drop is recorded, never raised
            self._record_abandoned(
                _degradation(
                    "forget", CODE_VECTOR_DROP_FAILED, "a forgotten record's vector stayed", exc
                )
            )
            return
        with self._lock:
            self._vectors_dropped += dropped
