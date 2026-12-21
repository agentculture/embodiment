"""Gwen's document index: a private (0600) chunk store with embeddings (plan task t3).

The library's own ``q`` is a title/author filter only, so content search is built
here, on Gwen's side (c13). The index holds, per library item, its passages (the
reader's text) and its chunks (passages joined on passage boundaries up to
:data:`MAX_CHUNK_CHARS`, each with one vector from the injected ``embed``).

File layout follows :class:`embodiment.vectors.VectorCache`: one JSON file at the
path the caller passes, mode 0600, rewritten by atomic replace - once per mutating
call, or once per :meth:`DocumentIndex.batch` block, never once per chunk. The path
is never inside an eidetic store (h8): the room's memory and the library's text
have different lifetimes and different owners.

Reconcile (c33, h20): the library's catalog, keyed by (item id, sha256), is the
truth. An item the catalog dropped loses its chunks AND its stored passages; an
item whose sha256 changed is purged at once (no citation can quote the old text)
and reported ``changed`` so the caller re-fetches and re-upserts it. Search, item
and passage reads only ever answer for ids in the last reconciled catalog - an
index that was never reconciled cites nothing.

Kinds (c38): transcripts and articles are searched by default; a book is embedded
and searched only when its item id is opted in (``book_ids``), because its recall
cost is unmeasured. Nothing here expires by age - the module has no clock - so a
newspaper issue stays in the index for as long as the library holds it.

``embed`` is ``text -> list[float]``; the daemon wires the real ``gemma2-embed``
client later. An embed failure stores nothing partial and raises
:class:`IndexRefused` with a fixed code for the caller (sync) to count.

Passages are duck-typed (t2's ``epub.Passage`` or a mapping with the same names:
``anchor, heading, text, start_s, end_s, speaker``) so this module never imports
the extractor.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Optional

from embodiment import safe_reason
from embodiment.library.index.common import (  # noqa: F401  # re-exported: the moved names
    _META_FIELDS,
    _PASSAGE_FIELDS,
    BOOK_KIND,
    CHUNK_SEPARATOR,
    DEFAULT_KINDS,
    INDEX_VERSION,
    MAX_CHUNK_CHARS,
    MAX_CHUNK_LINKS,
    MAX_REASON_CHARS,
    MIN_CHUNK_CHARS,
    TODO_KIND,
    Embed,
    Hit,
    IndexRefused,
    PassageLike,
    _add_links,
    _chunks,
    _cosine,
    _embed_text,
    _field,
    _fits,
    _identity,
    _item_id,
    _links,
    _meta,
    _numeric_vector,
    _passage,
    _reason,
    _split_long,
    _valid_item,
)
from embodiment.library.index.search import (  # noqa: F401  # re-exported: the moved names
    _IndexSearch,
)


class DocumentIndex(_IndexSearch):
    """Library chunks + vectors in one 0600 file at *path*; never raises on IO."""

    def __init__(
        self,
        path: Any,
        *,
        embed: Embed,
        model_tag: str,
        book_ids: Iterable[Any] = (),
    ) -> None:
        self.path = Path(path)
        if ".eidetic" in self.path.parts:
            raise ValueError("the document index never lives inside an eidetic store")
        self.model_tag = model_tag
        self.book_ids = frozenset(str(x) for x in book_ids)
        self.degradations: list[str] = []
        self._embed = embed
        self._lock = threading.RLock()
        self._depth = 0
        self._dirty = False
        self._items: dict[str, dict] = {}
        self._catalog: Optional[set[str]] = None
        self._load()

    # -- persistence ------------------------------------------------------

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            self._degrade("document index unreadable", exc)
            return
        try:
            data = json.loads(raw)
            items, catalog = data["items"], data["catalog"]
            if not isinstance(items, dict):
                raise ValueError("items is not an object")
        except (ValueError, KeyError, TypeError) as exc:
            self._degrade("document index unreadable", exc)
            return
        if isinstance(catalog, list):
            self._catalog = {str(x) for x in catalog}
        if data.get("model_tag") != self.model_tag or data.get("version") != INDEX_VERSION:
            self.degradations.append("document index built for another model; re-indexing")
            return
        self._items = {str(k): v for k, v in items.items() if _valid_item(v)}

    def _degrade(self, what: str, exc: BaseException) -> None:
        self.degradations.append(f"{what}: {_reason(safe_reason.describe_exception(exc))}")

    def _save(self) -> None:
        payload = {
            "version": INDEX_VERSION,
            "model_tag": self.model_tag,
            "catalog": sorted(self._catalog) if self._catalog is not None else None,
            "items": self._items,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                with contextlib.suppress(OSError):
                    os.remove(tmp)
                raise
            os.replace(tmp, self.path)
        except OSError as exc:
            self._degrade("document index not persisted", exc)

    def _commit(self) -> None:
        """Persist now, or at the end of the enclosing :meth:`batch`."""
        if self._depth:
            self._dirty = True
        else:
            self._save()

    @contextlib.contextmanager
    def batch(self) -> Iterator[None]:
        """Defer every write inside the block to ONE atomic save at its end.

        The lock is not held across the block, so a recall's :meth:`search`
        never waits for a sync tick's embedding.
        """
        with self._lock:
            self._depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._depth -= 1
                if not self._depth and self._dirty:
                    self._dirty = False
                    self._save()

    # -- writes -----------------------------------------------------------

    def wants(self, item_meta: Any) -> bool:
        """False for a to-do list, and for a book whose id is not opted in; True otherwise."""
        kind = str(_field(item_meta, "kind") or "")
        if kind == TODO_KIND:
            return False
        if kind != BOOK_KIND:
            return True
        return _item_id(item_meta) in self.book_ids

    def _embed_chunk(self, chunk: dict, title: Any = None) -> list[float]:
        try:
            value = self._embed(_embed_text(chunk, title))
        except Exception as exc:  # noqa: BLE001  # an embedder failure is a typed refusal
            raise IndexRefused("embed_failed", _reason(safe_reason.describe_exception(exc)))
        vector = _numeric_vector(value)
        if vector is None:
            raise IndexRefused("embed_failed", "embedding is not a numeric list")
        return vector

    def upsert_item(self, item_meta: Any, passages: Iterable[Any]) -> int:
        """Index one item; return the number of chunks embedded (0 when sha256 is unchanged).

        Raises :class:`IndexRefused` (``bad_item``, ``book_not_opted_in``,
        ``embed_failed``); on a refusal the index is unchanged.
        """
        item_id, sha = _identity(item_meta)
        if not self.wants(item_meta):
            raise IndexRefused("book_not_opted_in", "books are indexed only by opt-in")
        with self._lock:
            existing = self._items.get(item_id)
            if existing is not None and existing["sha256"] == sha:
                return 0
        stored = [_passage(p) for p in passages]
        chunks = _chunks(stored)
        title = _meta(item_meta).get("title")
        for chunk in chunks:
            chunk["vec"] = self._embed_chunk(chunk)
            if title:
                chunk["tvec"] = self._embed_chunk(chunk, title)
        with self._lock:
            self._items[item_id] = {
                "sha256": sha,
                "meta": _meta(item_meta),
                "passages": stored,
                "chunks": chunks,
            }
            self._commit()
        return len(chunks)

    def remove_item(self, item_id: Any) -> bool:
        """Purge one item's chunks and passages; True if it was present."""
        with self._lock:
            if self._items.pop(str(item_id), None) is None:
                return False
            self._commit()
        return True

    def reconcile(self, catalog: Iterable[Any]) -> dict[str, list[str]]:
        """Bring the index in step with the library's catalog by (item id, sha256).

        Dropped items are purged; changed items are reported for re-indexing and
        KEPT, old passages and old metadata together, until :meth:`upsert_item`
        replaces them whole; unchanged items get the catalog's metadata. The
        catalog's ids become the only ids search may return.

        Review of PR #98 (2026-10-24): a changed item used to be purged here, at
        once, while its re-index runs in later bounded sync ticks that can stop
        (``embed_failed``, the live-turn gate) — so a re-uploaded document vanished
        from search and the reader until a tick got to it. A kept item still
        differs by sha256, so every reconcile reports it ``changed`` again and the
        sync retries it; the library still holds the id, so a citation of the old
        version never names an item the library dropped.
        """
        entries: dict[str, Any] = {}
        for entry in catalog:
            item_id = _item_id(entry)
            if item_id is not None:
                entries[item_id] = entry
        with self._lock:
            removed = [i for i in self._items if i not in entries]
            changed = [
                i
                for i, entry in entries.items()
                if i in self._items and self._items[i]["sha256"] != _field(entry, "sha256")
            ]
            added = [i for i in entries if i not in self._items]
            for item_id in removed:
                del self._items[item_id]
            refreshed = self._refresh_meta(entries, frozenset(changed))
            if removed or changed or refreshed or self._catalog != set(entries):
                self._catalog = set(entries)
                self._commit()
        return {"added": added, "changed": changed, "removed": removed}

    def _refresh_meta(self, entries: dict[str, Any], changed: frozenset) -> bool:
        """Catalog metadata onto unchanged items; a changed one keeps the metadata
        its stored passages were indexed with until it is replaced."""
        touched = False
        for item_id, item in self._items.items():
            if item_id in changed:
                continue
            meta = _meta(entries[item_id])
            if item["meta"] != meta:
                item["meta"] = meta
                touched = True
        return touched

    # -- reads ------------------------------------------------------------
