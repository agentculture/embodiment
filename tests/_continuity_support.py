"""Shared helpers of the ``tests/test_continuity*.py`` parts."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest


def _fake_embed(texts: list[str]) -> list[list[float]]:
    """A deterministic, offline stand-in for coherence's embedding endpoint."""
    out: list[list[float]] = []
    for text in texts:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        out.append([byte / 255.0 for byte in digest[:16]])
    return out


def _artifact(tmp_path: Path, text: str = "The team migrated the store after data loss.\n") -> Path:
    path = tmp_path / "artifact.md"
    path.write_text(text, encoding="utf-8")
    return path


def _record(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"id": "rec-1", "text": "hello world", "type": "note"}
    base.update(overrides)
    return base


@pytest.fixture
def clean_store_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee no ambient store pin leaks into (or out of) a test."""
    monkeypatch.delenv("EIDETIC_DATA_DIR", raising=False)
    monkeypatch.delenv("DR_DATA_DIR", raising=False)
