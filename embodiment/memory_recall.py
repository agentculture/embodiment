"""Recall of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory_codes import (
    CODE_CLOSED,
    CODE_DEADLINE_EXCEEDED,
    CODE_EMBEDDER_OFFLINE,
    CODE_SATURATED,
    CODE_VECTOR_CACHE_MISMATCH,
)
from embodiment.memory_common import (
    _CLOSED_REASON,
    DEFAULT_DEADLINE,
    DEFAULT_MODE,
    DEFAULT_TOP_K,
    DOCUMENT_PROMPT,
    FAST_MODE,
    INGEST_VISIBILITY,
    PRIVATE,
    RECALL_MODE_LEXICAL,
    RECALL_MODE_SEMANTIC,
    SEMANTIC_MODE,
    SEMANTIC_MODES,
)
from embodiment.memory_helpers import (
    _degradation,
    _failure_code,
    _SemanticOutcome,
    vector_model_tag,
)
from embodiment.memory_results import RecallResult
from embodiment.safe_reason import describe_exception
from embodiment.vectors import EMBED_ROLE


class _RoomRecall:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    # -- reading ------------------------------------------------------------

    def recall(
        self,
        query: str,
        *,
        deadline: float = DEFAULT_DEADLINE,
        mode: str = DEFAULT_MODE,
        top_k: int = DEFAULT_TOP_K,
        visibility: str = PRIVATE,
        reinforce: bool = True,
    ) -> RecallResult:
        """Search the pinned store, bounded by *deadline* seconds.

        *visibility* is the **query** scope, not a write: ``private`` is the
        default because a private record is served only to a query in the same
        scope *and* visibility (eidetic's ``can_serve``), while public records
        are served to either — so the private query is the one that sees
        everything this daemon wrote.

        Returns :class:`RecallResult` on every path. A missed deadline yields no
        records, ``mode=None`` and one :data:`CODE_DEADLINE_EXCEEDED`
        degradation; the worker behind it is abandoned and reaped (see the
        module docstring). A saturated layer refuses with :data:`CODE_SATURATED`
        instead of queueing behind work nobody is waiting for any more.
        """
        future, refusal = self._submit(
            lambda: self._work(query, mode, top_k, visibility, reinforce)
        )
        if future is None:
            return RecallResult(
                ok=False,
                records=[],
                mode=None,
                degradations=(
                    _degradation(
                        "recall",
                        refusal or CODE_CLOSED,
                        (
                            "every in-flight memory slot is occupied; this recall was "
                            "refused rather than queued"
                            if refusal == CODE_SATURATED
                            else _CLOSED_REASON
                        ),
                    ),
                ),
            )

        try:
            resolved, outcome, degradations = future.result(timeout=max(0.0, float(deadline)))
        except FutureTimeoutError:
            self._abandon(future, deadline)
            self._last_mode = None
            return RecallResult(
                ok=False,
                records=[],
                mode=None,
                degradations=(
                    _degradation(
                        "recall",
                        CODE_DEADLINE_EXCEEDED,
                        f"recall did not answer within {deadline}s; the turn continued "
                        "without memories and the worker was abandoned",
                    ),
                ),
            )
        except Exception as exc:  # noqa: BLE001  # a worker failure never reaches the host
            self._last_mode = None
            return RecallResult(
                ok=False,
                records=[],
                mode=None,
                degradations=(
                    _degradation("recall", _failure_code(exc), "the recall worker failed", exc),
                ),
            )

        self._last_mode = resolved
        relevance = getattr(outcome, "relevance", None)
        semantic = resolved == RECALL_MODE_SEMANTIC and isinstance(outcome, _SemanticOutcome)
        if semantic:
            self._last_relevance = relevance
        seam_degradation = self._safe_degradation(getattr(outcome, "degradation", None))
        if seam_degradation is not None:
            degradations = degradations + [seam_degradation]
        return RecallResult(
            ok=bool(getattr(outcome, "ok", False)),
            records=list(getattr(outcome, "records", []) or []),
            mode=resolved,
            degradations=tuple(degradations),
            relevance=relevance if semantic else None,
            threshold=self._threshold if semantic else None,
        )

    def _work(
        self, query: str, mode: str, top_k: int, visibility: str, reinforce: bool
    ) -> tuple[str, Any, list[Degradation]]:
        """The whole bounded job: resolve the mode, then recall under it.

        Runs in the executor so the embed probe is inside the same deadline as
        the recall it informs — a probe outside the bound would be a second,
        unbounded blocking call on the fast path to a spoken turn.
        """
        degradations: list[Degradation] = []
        effective = mode
        resolved = RECALL_MODE_LEXICAL

        refusal = self._root_refusal()
        if refusal is not None:
            outcome = continuity.RecallOutcome(ok=False, records=[], degradation=refusal)
            return resolved, outcome, degradations

        if mode == SEMANTIC_MODE:
            semantic = self._semantic_work(query, top_k, visibility, reinforce, degradations)
            if semantic is not None:
                return RECALL_MODE_SEMANTIC, semantic, degradations
            # Demoted, and the reason is already on *degradations*: run the
            # keyword path exactly as a keyword recall would.
            mode = FAST_MODE
            effective = FAST_MODE

        if mode in SEMANTIC_MODES:
            online, probe_degradation = self._probe()
            if online:
                resolved = RECALL_MODE_SEMANTIC
            else:
                effective = FAST_MODE
                degradations.append(probe_degradation)

        outcome = self._recall_fn(
            query,
            data_dir=self._data_dir,
            scope=self._scope,
            visibility=visibility,
            top_k=top_k,
            mode=effective,
            reinforce=reinforce,
            backend=self._backend,
        )
        if reinforce:
            # Recall is not read-only: eidetic reinforces every hit, which
            # rewrites the file and resets its mode exactly as a write does.
            self._tighten_scope()
        if self._ingest_scope is not None:
            outcome = self._merge_ingest(outcome, query, effective, top_k, reinforce, degradations)
        return resolved, outcome, degradations

    def _merge_ingest(
        self,
        outcome: Any,
        query: str,
        mode: str,
        top_k: int,
        reinforce: bool,
        degradations: list[Degradation],
    ) -> Any:
        """Add the ingest scope's hits to *outcome* — same job, same deadline.

        Exactly one more scope (private), read by the same worker the caller is
        already bounding. A failure there costs the ingest hits and is recorded;
        it never costs the room's own.
        """
        try:
            extra = self._recall_fn(
                query,
                data_dir=self._data_dir,
                scope=self._ingest_scope,
                visibility=INGEST_VISIBILITY,
                top_k=top_k,
                mode=mode,
                reinforce=reinforce,
                backend=self._backend,
            )
        except Exception as exc:  # noqa: BLE001  # the ingest scope never costs the room's hits
            degradations.append(
                _degradation("recall", _failure_code(exc), "the ingest-scope recall failed", exc)
            )
            return outcome
        if reinforce:
            self._tighten_scope(self._ingest_scope)
        seam = self._safe_degradation(getattr(extra, "degradation", None))
        if seam is not None:
            degradations.append(seam)
        merged = list(getattr(outcome, "records", []) or []) + list(
            getattr(extra, "records", []) or []
        )

        def rank(record: Any) -> float:
            score = record.get("score") if isinstance(record, Mapping) else None
            return float(score) if isinstance(score, (int, float)) else 0.0

        merged.sort(key=rank, reverse=True)
        return continuity.RecallOutcome(
            ok=bool(getattr(outcome, "ok", False)),
            records=merged[: max(0, int(top_k))],
            degradation=getattr(outcome, "degradation", None),
        )

    def _probe(self) -> tuple[bool, Degradation]:
        """``(online, degradation_if_not)`` — eidetic's silent fallback, observed.

        The degradation is built on both branches and simply discarded when the
        endpoint answers: building it lazily would mean a branch where a
        demotion happens with nothing recorded, which is the failure C3 names.
        """
        reason = (
            "the embedding endpoint did not answer; this recall was demoted to "
            f"{FAST_MODE!r} rather than letting eidetic fall back to a lexical "
            "hash embedding silently"
        )
        try:
            online = bool(self._embed_probe())
        except Exception as exc:  # noqa: BLE001  # an unreachable embedder is not an error
            return False, _degradation("recall", CODE_EMBEDDER_OFFLINE, reason, exc)
        return online, _degradation("recall", CODE_EMBEDDER_OFFLINE, reason)

    # -- semantic recall over cached vectors (t12) --------------------------

    def _check_vector_cache(self) -> None:
        """Refuse a cache made in another vector space, loudly (C3)."""
        if self._embedder is None or self._vector_cache is None:
            return
        expected = vector_model_tag(str(getattr(self._embedder, "model", EMBED_ROLE)))
        if getattr(self._vector_cache, "model", None) != expected:
            self._vector_cache = None
            self._record_abandoned(
                _degradation(
                    "recall",
                    CODE_VECTOR_CACHE_MISMATCH,
                    "the vector cache's model tag does not name this embedder and the "
                    f"{DOCUMENT_PROMPT!r} prompt; semantic recall is off and every "
                    "semantic recall demotes to keyword",
                )
            )

    @property
    def _semantic_ready(self) -> bool:
        return self._embedder is not None and self._vector_cache is not None

    def _embedder_role(self) -> str:
        return str(getattr(self._embedder, "model", None) or EMBED_ROLE)

    def _embedder_state(self) -> dict[str, Any]:
        if self._embedder is None:
            return {"online": None, "reason": ""}
        try:
            state = self._embedder.state()
        except Exception as exc:  # noqa: BLE001  # an unreadable state reads as unknown
            return {"online": None, "reason": describe_exception(exc)}
        return state if isinstance(state, Mapping) else {"online": None, "reason": ""}

    def _reprobe(self) -> None:
        try:
            self._embedder.maybe_reprobe()
        except Exception as exc:  # noqa: BLE001  # a failed re-probe is recorded, not raised
            self._record_abandoned(
                _degradation("recall", CODE_EMBEDDER_OFFLINE, "the embedder re-probe failed", exc)
            )

    def _count(self, key: str, by: int = 1) -> None:
        with self._lock:
            self._semantic[key] += by

    def _demote(self, degradations: list[Degradation], reason: str) -> None:
        self._count("demotions")
        degradations.append(
            _degradation(
                "recall",
                CODE_EMBEDDER_OFFLINE,
                f"{reason}; this recall was demoted to {FAST_MODE!r} (embedder role "
                f"{self._embedder_role()!r})",
            )
        )
