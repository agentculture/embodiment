"""Part 16 of the ``tests/test_memory.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from embodiment import memory as mem
from tests._memory_support import (
    _NEAR,
    _Q,
    _FakeEmbedder,
    _settle,
)


class TestSemanticRecallAgainstARealStore:
    """The default seams end to end: real continuity, real eidetic, a fake embedder."""

    def test_remember_backfill_then_recall_semantically(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder(
            {"the spare key is in the blue drawer": _NEAR, "where is the key": _Q}
        )
        room = mem.RoomMemory(
            tmp_path / "store",
            scope="gwen",
            semantic=mem.SemanticRecall(
                embedder=embedder,
                vector_cache=mem.vector_cache_for(tmp_path / "vectors"),
                similarity_threshold=0.5,
            ),
        )
        try:
            assert room.remember("the spare key is in the blue drawer", deadline=5.0).ok
            assert room.remember("the meeting moved to thursday", deadline=5.0).ok
            _settle(room)
            assert room.backfill_tick()["remaining"] == 0
            result = room.recall("where is the key", mode=mem.SEMANTIC_MODE, deadline=5.0)
            again = room.recall("where is the key", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            room.close()
        assert result.ok, result.degradations
        assert [r["text"] for r in result.records] == ["the spare key is in the blue drawer"]
        assert again.records, "reinforced once"
        assert again.records[0]["recall_count"] == 1, "reinforced once"


class TestConstructorParameterObjects:
    """S107: ``RoomMemory.__init__`` takes its seams and semantic settings as two
    parameter objects, so the signature stays within Sonar's 13-parameter bound."""

    def test_init_has_at_most_thirteen_parameters(self) -> None:
        import inspect

        params = [p for p in inspect.signature(mem.RoomMemory.__init__).parameters if p != "self"]
        assert len(params) <= 13, params

    def test_seams_object_reaches_the_write(self, tmp_path: Path) -> None:
        calls: list[Any] = []

        def fake_remember(*args: Any, **kwargs: Any) -> Any:
            calls.append((args, kwargs))
            return None

        room = mem.RoomMemory(tmp_path / "store", seams=mem.MemorySeams(remember_fn=fake_remember))
        try:
            room.remember("a fact")
        finally:
            room.close()
        assert calls, "the injected remember_fn was never called"

    def test_semantic_object_sets_threshold_and_embedder(self, tmp_path: Path) -> None:
        sentinel = object()
        room = mem.RoomMemory(
            tmp_path / "store",
            semantic=mem.SemanticRecall(embedder=sentinel, similarity_threshold=0.42),
        )
        try:
            assert room._embedder is sentinel
            assert room._threshold == pytest.approx(0.42)
        finally:
            room.close()

    def test_defaults_without_objects(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store")
        try:
            assert room._embedder is None
            assert room._threshold == pytest.approx(mem.DEFAULT_SIMILARITY_THRESHOLD)
        finally:
            room.close()
