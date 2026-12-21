"""Shared helpers for the ``test_daemon_drain`` parts."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from embodiment import continuity
from embodiment import memory as mem
from embodiment.daemon import drain as dr
from embodiment.ingest import contract
from embodiment.ingest.spool import Spool

pytestmark = pytest.mark.skipif(
    not continuity.eidetic_available(), reason="eidetic is not installed"
)

DAY = 86400.0

ISSUE = "2026-09-01"

ISSUE_EPOCH = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


class Clock:
    def __init__(self, start: float = ISSUE_EPOCH) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, code: str, reason: str) -> None:
        self.calls.append((code, reason))

    def codes(self) -> list[str]:
        return [c for c, _ in self.calls]


@pytest.fixture
def spool(tmp_path: Path) -> Spool:
    return Spool.for_state_dir(tmp_path / "state")


@pytest.fixture
def room(tmp_path: Path):
    r = mem.RoomMemory(tmp_path / "store", scope="gwen", ingest_scope=mem.INGEST_SCOPE)
    yield r
    r.close()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


def _drain(spool: Spool, room: mem.RoomMemory, clock: Clock, rec: Recorder, **kw: Any) -> dr.Drain:
    return dr.Drain(spool, room, record=rec, clock=clock, **kw)


def _pocket(recording: str, n: int, *, start: int = 0) -> list[dict[str, Any]]:
    lines = [
        json.dumps(
            {
                "id": f"pocket:{recording}:fact:{i}",
                "type": "fact",
                "text": f"synthetic fact {i} of recording {recording} about otters",
                "metadata": {
                    "source": "pocket",
                    "recording_id": recording,
                    "title": "synthetic title",
                    "date": "2026-08-30",
                },
            }
        )
        for i in range(start, start + n)
    ]
    batch = contract.validate_batch(lines, created="2026-09-01")
    assert isinstance(batch, contract.Batch), batch
    return [dict(r) for r in batch.records]


def _newspaper(issue: str, n: int, word: str = "turtles") -> list[dict[str, Any]]:
    lines = [
        json.dumps(
            {
                "id": f"newspaper:{issue}:item:{i}",
                "type": "item",
                "text": f"synthetic newspaper item {i} of {issue} about {word}",
                "metadata": {
                    "source": "newspaper",
                    "issue_date": issue,
                    "section": "science",
                    "url": "https://example.invalid/item",
                },
            }
        )
        for i in range(n)
    ]
    batch = contract.validate_batch(lines, created=issue)
    assert isinstance(batch, contract.Batch), batch
    return [dict(r) for r in batch.records]


def _stored(room: mem.RoomMemory) -> dict[str, dict[str, Any]]:
    rows = mem._enumerate_scope(
        data_dir=room.data_dir, scope=mem.INGEST_SCOPE, visibility="private", backend="files"
    )
    return {r["id"]: r for r in rows}


def _scope_file(room: mem.RoomMemory) -> Path:
    return room.data_dir / f"{mem.INGEST_SCOPE}__private.jsonl"


#: Fields the store itself owns and may move on any read or write.
_STORE_OWNED = ("last_recall", "recall_count")


def _normalised(room: mem.RoomMemory) -> list[dict[str, Any]]:
    rows = []
    for line in _scope_file(room).read_text("utf-8").splitlines():
        row = json.loads(line)
        for key in _STORE_OWNED:
            row.get("metadata", {}).pop(key, None)
        rows.append(row)
    return sorted(rows, key=lambda r: r["id"])


def _recall_ids(room: mem.RoomMemory, query: str) -> list[str]:
    result = room.recall(query, deadline=5.0, mode="keyword", top_k=50)
    assert result.ok, result
    return sorted(r["id"] for r in result.records)


def _lifecycle(room: mem.RoomMemory) -> dict[str, str]:
    return {i: r.get("lifecycle") for i, r in _stored(room).items()}


# ── criterion 2: killed between records, re-run completes idempotently ──


class _Killed(BaseException):
    """Stands in for the process dying: not an Exception, so nothing catches it."""
