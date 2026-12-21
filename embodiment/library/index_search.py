"""The document index's search and reads (moved from :mod:`embodiment.library.index`)."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any, Callable, Optional

from embodiment.library.index_common import BOOK_KIND, DEFAULT_KINDS, Hit, _cosine, _numeric_vector


class _IndexSearch:
    """Searching the index and reading items and passages back."""

    def _citable(self, item_id: str) -> bool:
        return self._catalog is not None and item_id in self._catalog

    def _kind_allowed(self, item_id: str, kind: str, kinds: frozenset) -> bool:
        if kind not in kinds:
            return False
        return kind != BOOK_KIND or item_id in self.book_ids

    def search(
        self,
        query_vector: Any,
        *,
        kinds: Optional[Iterable[str]] = None,
        limit: int = 5,
        threshold: float = 0.0,
        where: Optional[Callable[[dict], bool]] = None,
    ) -> list[Hit]:
        """Chunks by cosine similarity, best first, ``score >= threshold``, at most *limit*.

        *kinds* defaults to :data:`DEFAULT_KINDS` (plus ``book`` when any book is
        opted in). Whatever *kinds* says, a book is returned only if its item id
        is in ``book_ids``, and any item only if the last reconciled catalog
        names it. *where*, given an item's metadata, narrows the items further
        (a day, a reader's kind).
        """
        query = _numeric_vector(query_vector)
        if query is None or limit <= 0:
            return []
        query_norm = math.sqrt(sum(x * x for x in query))
        if query_norm <= 0.0:
            return []
        allowed = frozenset(kinds) if kinds is not None else self._default_kinds()
        hits: list[Hit] = []
        with self._lock:
            for item_id, item in self._items.items():
                if (
                    self._citable(item_id)
                    and self._kind_allowed(item_id, item["meta"]["kind"], allowed)
                    and (where is None or where(item["meta"]))
                ):
                    hits.extend(self._score_item(item_id, item, query, query_norm, threshold))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]

    def _default_kinds(self) -> frozenset:
        kinds = set(DEFAULT_KINDS)
        if self.book_ids:
            kinds.add(BOOK_KIND)
        return frozenset(kinds)

    @staticmethod
    def _score_item(
        item_id: str, item: dict, query: list[float], query_norm: float, threshold: float
    ) -> list[Hit]:
        meta = item["meta"]
        hits = []
        for chunk in item["chunks"]:
            views = (_cosine(query, query_norm, chunk.get(key)) for key in ("vec", "tvec"))
            score = max((v for v in views if v is not None), default=None)
            if score is None or score < threshold:
                continue
            hits.append(
                Hit(
                    item_id=item_id,
                    title=meta["title"],
                    kind=meta["kind"],
                    created_at=meta.get("created_at"),
                    anchor=chunk["anchor"],
                    text=chunk["text"],
                    score=score,
                    start_s=chunk.get("start_s"),
                    end_s=chunk.get("end_s"),
                    heading=chunk.get("heading"),
                    links=tuple(tuple(pair) for pair in chunk.get("links") or ()),
                )
            )
        return hits

    def item(self, item_id: Any) -> Optional[dict]:
        """An item's metadata and passages (for the reader), or None if not citable."""
        key = str(item_id)
        with self._lock:
            item = self._items.get(key)
            if item is None or not self._citable(key):
                return None
            return {
                "id": key,
                "sha256": item["sha256"],
                **item["meta"],
                "passages": [dict(p) for p in item["passages"]],
            }

    def links_of(self, item_id: Any) -> set[str]:
        """Every link URL a citable item's passages carry (what Gwen may fetch)."""
        key = str(item_id)
        with self._lock:
            item = self._items.get(key)
            if item is None or not self._citable(key):
                return set()
            return {url for p in item["passages"] for _, url in p.get("links") or ()}

    def has_item(self, item_id: Any) -> bool:
        """True when :meth:`item` would return the item — without copying a passage.

        Review of PR #98 (2026-10-24): the catalog route tested existence with
        :meth:`item`, a copy of every passage under the lock, once per catalog entry.
        """
        key = str(item_id)
        with self._lock:
            return key in self._items and self._citable(key)

    def indexed_items(self) -> list[dict]:
        """Every citable item's id and metadata (no passages, no chunks), index order.

        What the catalog route serves when the daemon has not listed the library since
        it started (review of PR #98, 2026-10-24): the persisted index is the last
        catalog it knows.
        """
        with self._lock:
            return [
                {"id": key, **item["meta"]}
                for key, item in self._items.items()
                if self._citable(key)
            ]

    def read_passage(self, item_id: Any, anchor: str) -> Optional[dict]:
        """One stored passage by anchor, or None if the item or anchor is not citable."""
        item = self.item(item_id)
        if item is None:
            return None
        for passage in item["passages"]:
            if passage["anchor"] == anchor:
                return passage
        return None

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "items": len(self._items),
                "chunks": sum(len(i["chunks"]) for i in self._items.values()),
                "catalog": len(self._catalog) if self._catalog is not None else 0,
            }
