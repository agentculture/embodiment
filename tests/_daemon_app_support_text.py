"""Shared memory fakes and the text-turn helpers of the daemon application tests."""

from __future__ import annotations

import io
import json
import threading
from types import SimpleNamespace
from typing import Any, Optional

from embodiment.daemon import app as app_module
from tests import _daemon_app_support as _support
from tests._daemon_app_support import Harness, _sync_spawn
from tests._daemon_app_support_fakes import FakeEndpoint, FakeTts

harness = _support.harness


POCKET_TEXT = "synthetic: the otter survey moved to thursday"


NEWS_TEXT = "synthetic: the harbour bridge closes for repairs"


def _pocket_record(i: int = 0, timestamp: str = "01:05") -> dict[str, Any]:
    return {
        "id": f"pocket.rec{i}.fact.{i}",
        "text": POCKET_TEXT,
        "added_by": "culture-rules",
        "created": "2026-10-01",
        "metadata": {
            "source": "pocket",
            "recording_id": f"rec{i}",
            "title": "synthetic standup",
            "date": "2026-09-30",
            "timestamp": timestamp,
        },
    }


def _news_record() -> dict[str, Any]:
    return {
        "id": "newspaper.2026-10-01.item.0",
        "text": NEWS_TEXT,
        "added_by": "culture-rules",
        "created": "2026-10-01",
        "metadata": {
            "source": "newspaper",
            "issue_date": "2026-10-01",
            "section": "city",
            "url": "https://example.invalid/bridge",
        },
    }


class FakeSemanticMemory:
    """A RoomMemory stand-in whose recall says which mode was in effect.

    ``mode`` is what the "store" reports back (``semantic`` or a demotion to
    ``lexical``); ``relevance`` the best similarity it scored. Every call is kept
    so a test can see whether the d5 exact-substring fallback ran.
    """

    store_permission_failures = 0
    store_symlinks_skipped = 0
    store_non_files_skipped = 0
    store_root_is_symlink = False
    pending = 0
    abandoned_dropped = 0
    scope = "gwen"
    data_dir = "/dev/null"

    def __init__(
        self,
        records: Optional[list[dict[str, Any]]] = None,
        *,
        mode: str = "semantic",
        relevance: Optional[float] = 0.9,
        gate: Optional[threading.Event] = None,
    ) -> None:
        self.records = list(records or [])
        self.mode = mode
        self.relevance = relevance
        self.gate = gate
        self.calls: list[tuple[str, str]] = []
        self.last_recall_mode: Optional[str] = None
        self.backfill_started = 0
        self.backfill_stopped = 0
        self.order: list[str] = []
        self.remembered: list[str] = []

    def recall(self, query: str, *, mode: str = "keyword", **kwargs: Any) -> Any:
        from embodiment.memory import RecallResult

        self.calls.append((query, mode))
        if self.gate is not None:
            self.gate.wait(10.0)
        if mode == "exact":
            return RecallResult(ok=True, records=[], mode="lexical")
        self.last_recall_mode = self.mode
        semantic = self.mode == "semantic"
        return RecallResult(
            ok=True,
            records=[dict(r) for r in self.records],
            mode=self.mode,
            relevance=self.relevance if semantic else None,
            threshold=0.5 if semantic else None,
        )

    def remember(self, text: str, **kwargs: Any) -> Any:
        self.remembered.append(text)
        return SimpleNamespace(ok=True, record_id=f"r{len(self.remembered)}", degradation=None)

    def status(self) -> dict[str, Any]:
        return {
            "last_recall_mode": self.last_recall_mode,
            "embedder": {"role": "gemma2-embed", "configured": True, "online": True, "reason": ""},
            "similarity_threshold": 0.5,
        }

    def start_backfill(self, **kwargs: Any) -> bool:
        self.backfill_started += 1
        return True

    def stop_backfill(self, deadline: float = 1.0) -> bool:
        self.backfill_stopped += 1
        self.order.append("backfill")
        return True

    def close(self, deadline: float = 1.0) -> Any:
        self.order.append("memory")
        return SimpleNamespace(degradations=(), unconfirmed=())


class FakeCountingMemory(FakeSemanticMemory):
    """A semantic memory whose status carries RoomMemory's real counter shape.

    Every semantic recall counts one query embed and *active* scored
    candidates, exactly as ``RoomMemory._semantic_recall`` does, so the daemon
    can read the store size the last recall enumerated. The deadline each
    recall was handed is kept.
    """

    def __init__(self, active: int, *, configured: bool = True, **kwargs: Any) -> None:
        super().__init__([_pocket_record()], **kwargs)
        self.active = active
        self.configured = configured
        self.deadlines: list[float] = []
        self.counters = {"recalls": 0, "query_embeds": 0, "cached_hits": 0, "uncached_skipped": 0}
        self.exceed_next = False

    def recall(self, query: str, *, mode: str = "keyword", **kwargs: Any) -> Any:
        from embodiment.memory import CODE_DEADLINE_EXCEEDED, RecallResult, _degradation

        self.deadlines.append(kwargs.get("deadline"))
        if mode == "semantic" and self.configured:
            self.counters["recalls"] += 1
            self.counters["query_embeds"] += 1
            if self.exceed_next:
                self.exceed_next = False
                return RecallResult(
                    ok=False,
                    records=[],
                    mode=None,
                    degradations=(
                        _degradation("recall", CODE_DEADLINE_EXCEEDED, "synthetic deadline"),
                    ),
                )
            self.counters["cached_hits"] += self.active - 1
            self.counters["uncached_skipped"] += 1
        return super().recall(query, mode=mode, **kwargs)

    def status(self) -> dict[str, Any]:
        out = super().status()
        out["embedder"] = dict(out["embedder"], configured=self.configured)
        out["semantic"] = dict(self.counters)
        return out


class _TextTurnsHelpers:
    """Helpers shared by the two parts of TestTextTurns."""

    def _build(self, harness: Any, memory: Any = None, **overrides: Any) -> tuple[Harness, Any]:
        endpoint = FakeEndpoint()
        overrides.setdefault(
            "lanes",
            app_module.AppLanes(
                recall_spawn=_sync_spawn,
                tts=FakeTts(),
                stt=lambda audio, filename, content_type: "מה עם הלוטרות?",
            ),
        )
        h = harness(
            memory=memory or FakeSemanticMemory([_pocket_record(), _news_record()]),
            endpoints=lambda: endpoint,
            **overrides,
        )
        h.app.attach_ear("host", endpoint)
        return h, endpoint

    @staticmethod
    def _wav() -> bytes:
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(24000)
            handle.writeframes(b"\x00\x00" * 2400)
        return buf.getvalue()

    @staticmethod
    def _logged(h: Harness) -> list[dict]:
        path = h.app._current_session_log()
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def _hold_the_conversation(self, h: Harness) -> tuple[threading.Event, threading.Thread]:
        """A voice turn's stand-in: another thread holds the conversation until released."""
        held, release = threading.Event(), threading.Event()

        def voice_turn() -> None:
            with h.app._conversation:
                held.set()
                release.wait(10)

        holder = threading.Thread(target=voice_turn, daemon=True)
        holder.start()
        assert held.wait(5)
        return release, holder
