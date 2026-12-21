"""Part 13 of the ``tests/test_memory.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import memory as mem
from tests._memory_support import (
    _CACHED,
    _NEAR,
    _POOL,
    _PROMPT_SECONDS,
    _Q,
    _FakeEmbedder,
    _Lister,
    _outcome,
    _rec,
    _semantic_room,
)


class TestSemanticRecallOverCachedVectors:
    """Criteria 2-3: one embed, no probe, and a threshold that can return nothing."""

    def test_every_candidate_cached_makes_exactly_one_embed_and_no_probe(
        self, tmp_path: Path
    ) -> None:
        probes: list[int] = []
        lexical: list[Any] = []
        embedder = _FakeEmbedder({"which fact": _Q})
        room, _ = _semantic_room(
            tmp_path,
            _POOL,
            embedder,
            cached=_CACHED,
            probe=lambda: probes.append(1) or True,
            recall_fn=lambda *a, **k: lexical.append(k) or _outcome(),
            similarity_threshold=0.5,
        )
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            room.close()

        assert embedder.calls == [("which fact", mem.QUERY_PROMPT)]
        assert probes == []
        assert lexical == [], "the semantic path must not also run eidetic's recall"
        assert result.ok
        assert result.mode == mem.RECALL_MODE_SEMANTIC
        assert [r["id"] for r in result.records] == ["gwen-a", "gwen-b"]
        assert result.records[0]["score"] == pytest.approx(0.95, abs=0.01)
        assert result.relevance == pytest.approx(0.95, abs=0.01)
        assert result.threshold == 0.5
        assert result.degradations == ()

    def test_a_query_below_the_threshold_returns_zero_records(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder({"unrelated": [0.0, 0.0, 1.0]})
        room, _ = _semantic_room(
            tmp_path, _POOL, embedder, cached=_CACHED, similarity_threshold=0.5
        )
        try:
            result = room.recall("unrelated", mode=mem.SEMANTIC_MODE, deadline=5.0)
            status = room.status()
        finally:
            room.close()

        assert result.ok
        assert result.mode == mem.RECALL_MODE_SEMANTIC
        assert result.records == []
        assert result.relevance is not None
        assert result.relevance < 0.5
        assert status["semantic"]["below_threshold"] == 3
        assert status["semantic"]["returned"] == 0

    def test_the_threshold_is_a_config_value(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder({"which fact": _Q})
        strict, _ = _semantic_room(
            tmp_path / "a", _POOL, embedder, cached=_CACHED, similarity_threshold=0.9
        )
        loose, _ = _semantic_room(
            tmp_path / "b", _POOL, embedder, cached=_CACHED, similarity_threshold=0.5
        )
        try:
            a = strict.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
            b = loose.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            strict.close()
            loose.close()
        assert [r["id"] for r in a.records] == ["gwen-a"]
        assert [r["id"] for r in b.records] == ["gwen-a", "gwen-b"]

    def test_the_default_threshold_is_the_published_calibration(self) -> None:
        # docs/live-test-results/2026-10-23-recall-gemma2.md, threshold sweep:
        # (threshold, hit@5 of 48 labelled, false positives of 44 unrelated).
        sweep = {0.70: (40, 7), 0.715: (39, 2), 0.72: (34, 1), 0.78: (27, 0)}
        chosen = mem.DEFAULT_SIMILARITY_THRESHOLD
        assert chosen == 0.715
        # The selection rule the doc states: the highest hit@5 with false
        # positives at most 5% of the 44 unrelated queries.
        allowed = [t for t, (_, fp) in sweep.items() if fp / 44 <= 0.05]
        assert chosen == max(allowed, key=lambda t: (sweep[t][0], -t))
        assert sweep[chosen][0] > sweep[0.78][0], "the old default turned away paraphrases"
        # Provisional: n is small, chosen in-sample, and one held-out fold was 2/22 (9%).
        assert mem.SIMILARITY_THRESHOLD_CALIBRATED is False

    def test_top_k_applies_after_the_threshold(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder({"which fact": _Q})
        room, _ = _semantic_room(
            tmp_path, _POOL, embedder, cached=_CACHED, similarity_threshold=-1.0
        )
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, top_k=2, deadline=5.0)
        finally:
            room.close()
        assert [r["id"] for r in result.records] == ["gwen-a", "gwen-b"]

    def test_an_uncached_candidate_is_skipped_and_counted_never_embedded(
        self, tmp_path: Path
    ) -> None:
        embedder = _FakeEmbedder({"which fact": _Q})
        room, _ = _semantic_room(
            tmp_path,
            _POOL,
            embedder,
            cached={"alpha fact": _NEAR},
            similarity_threshold=0.5,
        )
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
            status = room.status()
        finally:
            room.close()
        assert embedder.calls == [("which fact", mem.QUERY_PROMPT)]
        assert [r["id"] for r in result.records] == ["gwen-a"]
        assert status["semantic"]["uncached_skipped"] == 2
        assert status["semantic"]["cached_hits"] == 1

    def test_archived_and_shadowed_candidates_are_never_scored(self, tmp_path: Path) -> None:
        pools = {
            ("gwen", "private"): [
                _rec("gwen-a", "alpha fact", lifecycle="archived"),
                _rec("gwen-b", "beta fact", lifecycle="shadowed"),
                _rec("gwen-c", "gamma fact"),
            ]
        }
        embedder = _FakeEmbedder({"q": [0.0, 1.0, 0.0]})
        room, _ = _semantic_room(
            tmp_path, pools, embedder, cached=_CACHED, similarity_threshold=-1.0
        )
        try:
            result = room.recall("q", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            room.close()
        assert [r["id"] for r in result.records] == ["gwen-c"]

    def test_a_public_query_never_sees_private_candidates(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder({"which fact": _Q})
        room, _ = _semantic_room(
            tmp_path, _POOL, embedder, cached=_CACHED, similarity_threshold=-1.0
        )
        try:
            result = room.recall(
                "which fact", mode=mem.SEMANTIC_MODE, visibility=mem.PUBLIC, deadline=5.0
            )
        finally:
            room.close()
        assert [r["id"] for r in result.records] == ["gwen-c"]

    def test_the_ingest_scope_is_scored_in_the_same_pool(self, tmp_path: Path) -> None:
        pools = dict(_POOL)
        pools[(mem.INGEST_SCOPE, mem.INGEST_VISIBILITY)] = [_rec("ing-1", "recorded fact")]
        embedder = _FakeEmbedder({"which fact": _Q})
        cached = dict(_CACHED, **{"recorded fact": [0.99, 0.1, 0.0]})
        room, _ = _semantic_room(
            tmp_path,
            pools,
            embedder,
            cached=cached,
            similarity_threshold=0.5,
            ingest_scope=mem.INGEST_SCOPE,
        )
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            room.close()
        assert [r["id"] for r in result.records] == ["ing-1", "gwen-a", "gwen-b"]
        assert embedder.calls == [("which fact", mem.QUERY_PROMPT)]

    def test_hits_are_reinforced_like_a_keyword_recall(self, tmp_path: Path) -> None:
        seen: list[dict[str, Any]] = []
        embedder = _FakeEmbedder({"which fact": _Q})
        cache = mem.vector_cache_for(tmp_path / "vectors")
        for text, vector in _CACHED.items():
            cache.put(text, vector)
        room = mem.RoomMemory(
            tmp_path / "store",
            scope="gwen",
            seams=mem.MemorySeams(list_fn=_Lister(_POOL), reinforce_fn=lambda **k: seen.append(k)),
            semantic=mem.SemanticRecall(
                embedder=embedder, vector_cache=cache, similarity_threshold=0.5
            ),
        )
        try:
            room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
            room.recall("which fact", mode=mem.SEMANTIC_MODE, reinforce=False, deadline=5.0)
        finally:
            room.close()
        assert len(seen) == 1
        assert sorted(seen[0]["ids"]) == ["gwen-a", "gwen-b"]

    def test_a_semantic_recall_is_bounded_by_its_own_deadline(self, tmp_path: Path) -> None:
        gate = threading.Event()
        embedder = _FakeEmbedder({"which fact": _Q}, block=gate)
        room, _ = _semantic_room(tmp_path, _POOL, embedder, cached=_CACHED)
        try:
            started = time.monotonic()
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=0.05)
            elapsed = time.monotonic() - started
        finally:
            gate.set()
            room.close()
        assert elapsed < _PROMPT_SECONDS
        assert result.mode is None
        assert result.records == []
        assert [d.code for d in result.degradations] == [mem.CODE_DEADLINE_EXCEEDED]

    def test_the_cache_tag_names_the_document_prompt(self, tmp_path: Path) -> None:
        cache = mem.vector_cache_for(tmp_path)
        assert "gemma2-embed" in cache.model
        assert mem.DOCUMENT_PROMPT in cache.model
        assert mem.QUERY_PROMPT == "Retrieval-query"
        assert mem.DOCUMENT_PROMPT == "Retrieval-document"

    def test_a_cache_for_another_prompt_is_refused_and_recorded(self, tmp_path: Path) -> None:
        from embodiment.vectors import VectorCache

        cache = VectorCache(tmp_path / "vectors", model="gemma2-embed")
        cache.put("alpha fact", _NEAR)
        embedder = _FakeEmbedder({"which fact": _Q})
        room = mem.RoomMemory(
            tmp_path / "store",
            scope="gwen",
            seams=mem.MemorySeams(list_fn=_Lister(_POOL), recall_fn=lambda *a, **k: _outcome()),
            semantic=mem.SemanticRecall(embedder=embedder, vector_cache=cache),
        )
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            room.close()
        assert result.mode == mem.RECALL_MODE_LEXICAL
        assert mem.CODE_VECTOR_CACHE_MISMATCH in [d.code for d in room.abandoned]
        assert embedder.calls == []
