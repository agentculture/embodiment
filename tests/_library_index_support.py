"""Shared helpers for the ``test_library_index`` parts (moved from ``test_library_index.py``)."""

from dataclasses import dataclass
from typing import Optional

from embodiment.library.index import DocumentIndex

VOCAB = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel")


@dataclass(frozen=True)
class P:
    """Stands in for t2's epub.Passage: same attribute names, no import."""

    anchor: str
    heading: Optional[str]
    text: str
    start_s: Optional[float] = None
    end_s: Optional[float] = None
    speaker: Optional[str] = None


class FakeEmbed:
    """Bag-of-words over a tiny vocabulary; counts every call."""

    def __init__(self):
        self.calls = []

    @property
    def content(self):
        """The content-view embeds: one per chunk (the context view starts with the
        item's title, "Item <id>" in these tests, and is counted apart)."""
        return [c for c in self.calls if not c.startswith("Item ")]

    def __call__(self, text):
        self.calls.append(text)
        words = text.lower().split()
        return [float(words.count(w)) for w in VOCAB] + [0.01]


def _vec(*words):
    return [float(w in words) for w in VOCAB] + [0.0]


def _meta(item_id, sha="s1", kind="article", title=None, created_at="2026-10-20T08:00:00Z"):
    return {
        "id": item_id,
        "sha256": sha,
        "kind": kind,
        "title": title or f"Item {item_id}",
        "created_at": created_at,
    }


def _index(tmp_path, embed=None, **kw):
    return DocumentIndex(
        tmp_path / "library" / "index.json", embed=embed or FakeEmbed(), model_tag="m1", **kw
    )
