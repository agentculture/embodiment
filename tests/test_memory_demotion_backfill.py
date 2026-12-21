"""Part 14 of the ``tests/test_memory.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path
from typing import Any

from embodiment import memory as mem
from embodiment.vectors import EmbedResult
from tests._memory_support import (
    _CACHED,
    _POOL,
    _PROMPT_SECONDS,
    _Q,
    _FakeEmbedder,
    _outcome,
    _rec,
    _record,
    _semantic_room,
)


class TestSemanticRecallDemotesToKeyword:
    """Criterion 5: keyword is the rollback, and an unreachable embedder demotes, loudly."""

    def test_an_unreachable_embedder_demotes_with_a_recorded_degradation(
        self, tmp_path: Path
    ) -> None:
        seen: list[str] = []
        embedder = _FakeEmbedder(down=True)
        room, _ = _semantic_room(
            tmp_path,
            _POOL,
            embedder,
            cached=_CACHED,
            recall_fn=lambda q, **k: seen.append(k["mode"]) or _outcome([_record("kw")]),
        )
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
            status = room.status()
        finally:
            room.close()
        assert seen == [mem.FAST_MODE]
        assert result.mode == mem.RECALL_MODE_LEXICAL
        assert [d.code for d in result.degradations] == [mem.CODE_EMBEDDER_OFFLINE]
        assert result.relevance is None
        assert len(embedder.calls) == 1
        assert status["embedder"]["role"] == "gemma2-embed"
        assert status["embedder"]["online"] is False
        assert status["semantic"]["demotions"] == 1
        assert status["last_recall_mode"] == mem.RECALL_MODE_LEXICAL

    def test_a_known_offline_embedder_is_not_called_and_a_reprobe_is_asked(
        self, tmp_path: Path
    ) -> None:
        embedder = _FakeEmbedder(online=False)
        room, _ = _semantic_room(tmp_path, _POOL, embedder, cached=_CACHED)
        try:
            result = room.recall("which fact", mode=mem.SEMANTIC_MODE, deadline=5.0)
        finally:
            room.close()
        assert embedder.calls == []
        assert embedder.reprobes == 1
        assert result.mode == mem.RECALL_MODE_LEXICAL
        assert [d.code for d in result.degradations] == [mem.CODE_EMBEDDER_OFFLINE]

    def test_semantic_without_an_embedder_demotes_with_a_recorded_degradation(
        self, tmp_path: Path
    ) -> None:
        seen: list[str] = []
        room = mem.RoomMemory(
            tmp_path / "store",
            seams=mem.MemorySeams(recall_fn=lambda q, **k: seen.append(k["mode"]) or _outcome()),
        )
        try:
            result = room.recall("anything", mode=mem.SEMANTIC_MODE, deadline=5.0)
            status = room.status()
        finally:
            room.close()
        assert seen == [mem.FAST_MODE]
        assert result.mode == mem.RECALL_MODE_LEXICAL
        assert [d.code for d in result.degradations] == [mem.CODE_EMBEDDER_OFFLINE]
        assert status["embedder"]["configured"] is False
        assert status["embedder"]["role"] == "gemma2-embed"

    def test_keyword_mode_never_touches_the_embedder(self, tmp_path: Path) -> None:
        seen: list[str] = []
        embedder = _FakeEmbedder({"which fact": _Q})
        room, _ = _semantic_room(
            tmp_path,
            _POOL,
            embedder,
            cached=_CACHED,
            recall_fn=lambda q, **k: seen.append(k["mode"]) or _outcome([_record("kw")]),
        )
        try:
            result = room.recall("which fact", deadline=5.0)
        finally:
            room.close()
        assert embedder.calls == []
        assert seen == [mem.FAST_MODE]
        assert result.mode == mem.RECALL_MODE_LEXICAL
        assert result.relevance is None
        assert [r["text"] for r in result.records] == ["kw"]


class TestTheBackgroundBackfill:
    """Criterion 4: bounded, background, at start; the recall path never embeds a candidate."""

    def _pools(self) -> dict[tuple[str, str], list[dict[str, Any]]]:
        return {
            ("gwen", "private"): [_rec(f"gwen-{i}", f"room fact {i}") for i in range(4)],
            ("gwen", "public"): [_rec("gwen-p", "public fact")],
            (mem.INGEST_SCOPE, mem.INGEST_VISIBILITY): [
                _rec("ing-0", "recorded fact 0"),
                _rec("ing-x", "archived fact", lifecycle="archived"),
            ],
        }

    def test_a_tick_is_bounded_and_ticks_cover_every_uncached_record(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder()
        room, cache = _semantic_room(
            tmp_path, self._pools(), embedder, ingest_scope=mem.INGEST_SCOPE
        )
        try:
            first = room.backfill_tick(max_records=2)
            assert first["embedded"] == 2
            assert first["remaining"] == 4
            while room.backfill_tick(max_records=2)["remaining"]:
                pass
            status = room.status()
        finally:
            room.close()
        texts = [f"room fact {i}" for i in range(4)] + ["public fact", "recorded fact 0"]
        assert all(cache.get(t) is not None for t in texts)
        assert cache.get("archived fact") is None, "an archived record needs no vector"
        assert {p for _, p in embedder.calls} == {mem.DOCUMENT_PROMPT}
        assert len(embedder.calls) == 6, "each record is embedded exactly once"
        assert status["backfill"]["embedded"] == 6
        assert status["backfill"]["remaining"] == 0

    def test_a_tick_stops_at_its_time_budget(self, tmp_path: Path) -> None:
        now = [0.0]

        class _Slow(_FakeEmbedder):
            def embed(self, text: str, prompt: str | None = None) -> EmbedResult:
                now[0] += 1.0
                return super().embed(text, prompt)

        embedder = _Slow()
        room, _ = _semantic_room(
            tmp_path, self._pools(), embedder, ingest_scope=mem.INGEST_SCOPE, clock=lambda: now[0]
        )
        try:
            report = room.backfill_tick(max_records=100, budget=2.5)
        finally:
            room.close()
        assert report["embedded"] == 3

    def test_backfill_runs_in_the_background_at_start_and_a_recall_never_waits(
        self, tmp_path: Path
    ) -> None:
        embedder = _FakeEmbedder({"room fact 1": _Q})
        room, cache = _semantic_room(
            tmp_path,
            self._pools(),
            embedder,
            ingest_scope=mem.INGEST_SCOPE,
            similarity_threshold=0.5,
        )
        try:
            assert room.start_backfill(busy_interval=0.001, idle_interval=0.05) is True
            assert room.start_backfill() is False, "one backfill at a time"
            limit = time.monotonic() + _PROMPT_SECONDS
            while room.status()["backfill"]["remaining"] != 0 and time.monotonic() < limit:
                time.sleep(0.005)
            assert room.status()["backfill"]["remaining"] == 0
            assert room.status()["backfill"]["running"] is True
            before = len(embedder.calls)
            result = room.recall("room fact 1", mode=mem.SEMANTIC_MODE, deadline=5.0)
            assert len(embedder.calls) - before == 1, "the recall embedded only its query"
            assert embedder.calls[-1] == ("room fact 1", mem.QUERY_PROMPT)
            assert [r["id"] for r in result.records] == ["gwen-1"]
            assert room.stop_backfill(deadline=2.0) is True
            assert room.status()["backfill"]["running"] is False
        finally:
            room.close()
        assert cache.get("recorded fact 0") is not None

    def test_an_offline_embedder_stops_the_tick_and_is_recorded_once(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder(down=True)
        room, _ = _semantic_room(tmp_path, self._pools(), embedder)
        try:
            first = room.backfill_tick()
            second = room.backfill_tick()
        finally:
            room.close()
        assert first["embedded"] == 0
        assert first["offline"] is True
        assert len(embedder.calls) == 1, "the first failure ends the tick"
        assert second["offline"] is True
        assert embedder.reprobes >= 1
        assert len(embedder.calls) == 1, "a known-offline embedder is not called again"
        codes = [d.code for d in room.abandoned]
        assert codes.count(mem.CODE_BACKFILL_OFFLINE) == 1

    def test_a_tick_writes_the_cache_file_once(self, tmp_path: Path) -> None:
        """d6: a backfill of N records saves once per tick, not once per vector."""
        pools = {("gwen", "private"): [_rec(f"gwen-{i}", f"fact number {i}") for i in range(40)]}
        room, cache = _semantic_room(tmp_path, pools, _FakeEmbedder())
        saves: list[int] = []
        real_save = cache._save
        cache._save = lambda: saves.append(1) or real_save()  # type: ignore[method-assign]
        try:
            report = room.backfill_tick(max_records=100)
        finally:
            room.close()
        assert report["embedded"] == 40
        assert len(saves) == 1
        assert stat.S_IMODE(os.stat(cache.path).st_mode) == 0o600
        reread = mem.vector_cache_for(tmp_path / "vectors")
        assert reread.degradations == []
        assert all(reread.get(f"fact number {i}") is not None for i in range(40))
        assert reread.drop("gwen-3") == 1

    def test_a_tick_cut_short_by_the_embedder_still_saves_what_it_embedded(
        self, tmp_path: Path
    ) -> None:
        class _DiesAfterTwo(_FakeEmbedder):
            def embed(self, text: str, prompt: str | None = None) -> EmbedResult:
                if len(self.calls) >= 2:
                    self.down = True
                return super().embed(text, prompt)

        room, cache = _semantic_room(tmp_path, self._pools(), _DiesAfterTwo())
        try:
            report = room.backfill_tick(max_records=100)
        finally:
            room.close()
        assert report["embedded"] == 2
        assert report["offline"] is True
        reread = mem.vector_cache_for(tmp_path / "vectors")
        assert sum(reread.get(f"room fact {i}") is not None for i in range(4)) == 2

    def test_a_tick_without_an_embedder_is_a_no_op(self, tmp_path: Path) -> None:
        room = mem.RoomMemory(tmp_path / "store")
        try:
            assert room.backfill_tick()["embedded"] == 0
            assert room.start_backfill() is False
        finally:
            room.close()

    def test_close_stops_a_running_backfill(self, tmp_path: Path) -> None:
        embedder = _FakeEmbedder()
        room, _ = _semantic_room(tmp_path, self._pools(), embedder)
        assert room.start_backfill(busy_interval=0.001, idle_interval=0.01)
        room.close(deadline=2.0)
        limit = time.monotonic() + _PROMPT_SECONDS
        while room.status()["backfill"]["running"] and time.monotonic() < limit:
            time.sleep(0.005)
        assert room.status()["backfill"]["running"] is False
