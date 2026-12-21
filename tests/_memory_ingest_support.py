"""Shared helpers of the ``tests/test_memory_ingest*.py`` parts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment import memory as mem
from embodiment.ingest import contract


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture
def room(tmp_path: Path):
    r = mem.RoomMemory(tmp_path / "store", scope="gwen", ingest_scope=mem.INGEST_SCOPE)
    yield r
    r.close()


def _batch(*specs: tuple) -> list[dict[str, Any]]:
    """Validated pocket records from ``(rec, kind, n, text[, supersedes_wire])`` tuples."""
    lines = []
    for spec in specs:
        rec, kind, n, text = spec[:4]
        line: dict[str, Any] = {
            "id": f"pocket:{rec}:{kind}:{n}",
            "type": "fact",
            "text": text,
            "metadata": {
                "source": "pocket",
                "recording_id": rec,
                "title": "t",
                "date": "2026-10-01",
            },
        }
        if len(spec) > 4:
            line["supersedes"] = spec[4]
        lines.append(json.dumps(line))
    batch = contract.validate_batch(lines, created="2026-10-22")
    assert isinstance(batch, contract.Batch), batch
    return list(batch.records)


def _stored(room: mem.RoomMemory, scope: str = mem.INGEST_SCOPE) -> dict[str, dict[str, Any]]:
    rows = mem._enumerate_scope(
        data_dir=room.data_dir, scope=scope, visibility="private", backend=room._backend
    )
    return {r["id"]: r for r in rows}


def _recall_ids(room: mem.RoomMemory, query: str) -> list[str]:
    result = room.recall(query, deadline=5.0, mode="keyword", top_k=50)
    return [r["id"] for r in result.records]
