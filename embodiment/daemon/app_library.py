"""embodiment.daemon.app_library, split out of :mod:`embodiment.daemon.app`.

The library lane (plan task t13): its names and bounds, the catalog, the documents
and the lane the daemon app is handed.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.http import server as server_module
from embodiment.library import tools as library_tools
from embodiment.library.client import LibraryError
from embodiment.library.document import Document, to_document

# ── the library lane (plan task t13) ──────────────────────────────────────────

#: The library degraded (a catalog listing, a retrieve call or a document fetch
#: failed); the reason is a fixed code from the library modules, never library text
#: or the key. Recorded on each transition into a fault, per part.
APP_LIBRARY_DEGRADED = "app-library-degraded"
#: The library is configured but could not be wired (bad URL, no state dir,
#: a model seam that was bound before the daemon saw it).
APP_LIBRARY_UNAVAILABLE = "app-library-unavailable"
#: A remember/forget the write guard refused (c31): library text was in the
#: turn's context and the operator's own turn did not ask for the write.
APP_LIBRARY_GUARDED_WRITE = "app-library-guarded-write"
#: A to-do's done state could not be saved (d16); the mark did not happen.
APP_TODO_NOT_SAVED = "app-todo-not-saved"
#: The library's to-do items could not be read (embodiment#105, c22): the list, a
#: fetch, or a parse failed. The reason is the source's fixed code; recorded on each
#: transition into it, and the recovery publishes ``state`` ``todos`` ``online``.
APP_TODOS_DEGRADED = "app-todos-degraded"
#: Indexing Gwen's settled conversations failed (d8): an embed refused, or the
#: logs could not be read. The reason is a fixed code or an exception's class.
APP_CONVERSATIONS_INDEX_FAILED = "app-conversations-index-failed"
#: The retired library index was removed on the first start without it (embodiment#107).
APP_LIBRARY_INDEX_RETIRED = "app-library-index-retired"
#: The refusal token the model reads back from a guarded write.
LIBRARY_GUARDED_REASON = "library-guarded"
#: The page routes' refusal while the library cannot answer (503).
LIBRARY_UNAVAILABLE_CODE = "library_unavailable"

#: The RETIRED document index: ``<state>/library/index.json``. Gwen keeps no copy of
#: the library any more (embodiment#107); the first start without it deletes the file
#: (:func:`retire_library_index`). The conversations index is a different file.
LIBRARY_DIRNAME = "library"
LIBRARY_INDEX_NAME = "index.json"
#: How often the catalog is listed again. A **judgement call**, not a measurement:
#: one metadata GET a minute keeps the shelf, the date filter and the reader's item
#: metas within a minute of the library; nothing waits on this clock (a page reads
#: the last list, never the library). Search does not depend on it: retrieve is live.
LIBRARY_CATALOG_INTERVAL_S = 60.0
#: Documents (an item's ``/text``) kept by the one provider, keyed by (id, sha256). A
#: **judgement call**, sized from the pre-flight run (2026-10-26): a search cites up to
#: ``LIBRARY_SEARCH_LIMIT`` items and looks each one up for its anchor, so at 4 a search
#: during a read evicted the book being read and every next paragraph fetched its 752 KB
#: ``/text`` again (20 refetches in 5 paragraphs). 12 holds one search's items plus the read.
LIBRARY_DOCUMENT_CACHE_ITEMS = 12
#: Retrieved passages' raw text kept for ``read_passage`` and the reader anchor: a
#: few turns' worth of searches (8 passages each).
LIBRARY_CHUNK_TEXTS = 256
#: Bounds resolving the reader anchors of one reply's (or one search's) sources: each
#: cited item's ``/text`` may be fetched (one GET, the client's own deadline) until
#: this much has passed; the rest keep an empty anchor and the reader opens at the
#: item's start. A **judgement call**: a page answer should not wait on a cold library.
LIBRARY_ANCHOR_BUDGET_S = 2.0
#: The round trip a to-do mark must close in (embodiment#105 acceptance 3: the
#: library line shows it within 60 s; culture-rules measured 2 s for its own part).
TODO_ROUND_TRIP_BOUND_S = 60.0
#: How often the library's ``kind=todo`` items are checked (c8), derived from the
#: bound it serves: two checks fit in it, so a mark's confirmation and a new
#: recording's list reach Gwen within the bound with one check to spare. The check
#: has no budget of its own: each GET is bounded by the library client's deadline.
TODO_CHECK_INTERVAL_S = TODO_ROUND_TRIP_BOUND_S / 2
#: Seconds until a to-do check a live turn deferred comes back.
LIBRARY_CATCH_UP_S = 5.0
#: How long "New conversation" waits for a turn in flight to finish: well inside the
#: HTTP control lane's own deadline, so the page's answer is the real outcome.
NEW_CONVERSATION_WAIT_S = 0.6 * server_module.DEFAULT_CONTROL_TIMEOUT_S
#: How often the settle watch looks for conversations that have gone quiet (d7).
#: Small beside the 30 min quiet period it serves, so an announcement is late by
#: at most this much; each look reads the bounded session-log listing only.
SETTLE_CHECK_S = 60.0
#: Hits one search route returns: the library tools' own cap.
LIBRARY_SEARCH_LIMIT = library_tools.MAX_LIMIT


@dataclass
class _LibraryDue:
    """When the library worker's two jobs are next due (monotonic seconds)."""

    todo: float = 0.0
    catalog: float = 0.0


class _TodosUnavailable(Exception):
    """The to-dos are not readable now (``list_todos`` reports a fault, not "none")."""


class LibraryItemUnknown(LookupError):
    """The item is not in the last catalog listed: nothing is fetched for it."""


def _catalog_meta(item: Any) -> dict[str, Any]:
    """One catalog item as the plain meta the tools and the catalog route read."""
    return {
        "id": str(getattr(item, "id", "")),
        "title": _text_or_empty(getattr(item, "title", "")),
        "kind": _text_or_empty(getattr(item, "kind", "")),
        "created_at": _text_or_empty(getattr(item, "created_at", "")),
    }


class LibraryCatalog:
    """The library's catalog as last listed (embodiment#107 t6): a live ``list_items``
    on the library worker's clock, never on a page load.

    The catalog route, ``search_library``'s date filter and the document provider read
    :meth:`items`: the last GOOD list, kept when a listing fails. ``listed_at`` says
    when that list was read; ``down`` is the failing listing's code until one succeeds.
    Nothing is downloaded, extracted or embedded: this is metadata only.
    """

    def __init__(self, client: Any, clock: Callable[[], float] = time.time) -> None:
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()
        self._items: Optional[tuple[Any, ...]] = None
        self._by_id: dict[str, Any] = {}
        self.listed_at: Optional[float] = None
        self.listings = 0
        self.failures_by_code: dict[str, int] = {}
        self.down: Optional[str] = None

    @property
    def gets(self) -> int:
        """The library client's own request counter (every one a GET)."""
        return int(getattr(self._client, "gets", 0) or 0)

    def refresh(self) -> Optional[str]:
        """List the catalog once. ``None`` when it was read, else its fixed code. Never
        raises; a failure keeps the last good list."""
        try:
            items = tuple(self._client.list_items())
        except LibraryError as exc:
            code = str(getattr(exc, "code", "") or LIBRARY_UNAVAILABLE_CODE)
        except Exception:  # noqa: BLE001  # a client bug is a bad answer, never a raise
            code = "library_bad_response"
        else:
            with self._lock:
                self._items = items
                self._by_id = {str(getattr(i, "id", "")): i for i in items}
                self.listed_at = self._clock()
                self.listings += 1
                self.down = None
            return None
        with self._lock:
            self.failures_by_code[code] = self.failures_by_code.get(code, 0) + 1
            self.down = code
        return code

    def items(self) -> Optional[tuple[Any, ...]]:
        """The last good list, or ``None`` before any listing succeeded."""
        with self._lock:
            return self._items

    def meta(self, item_id: Any) -> Optional[Any]:
        with self._lock:
            return self._by_id.get(str(item_id))

    def metas(self) -> list[dict[str, Any]]:
        """``[{id, title, kind, created_at}]`` for the tools (``catalog`` callable)."""
        return [_catalog_meta(item) for item in self.items() or ()]

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "catalog_items": len(self._items) if self._items is not None else 0,
                "last_listed_at": self.listed_at,
                "listings": self.listings,
                "catalog_failures_by_code": dict(self.failures_by_code),
                "catalog_down": self.down,
            }


class LibraryDocuments:
    """``item_id -> Document`` from the library's ``/text`` (t2's :func:`to_document`).

    ONE provider for the tools and the reader route (and t7's reading loop): the item's
    meta comes from the live :class:`LibraryCatalog`, and a small LRU keyed by
    ``(item_id, sha256)`` keeps the last few documents, so an item replaced in the
    library (a new sha256) is fetched again rather than served stale. An item not in
    the catalog raises :class:`LibraryItemUnknown` and fetches nothing; a library
    failure raises its :class:`LibraryError`.
    """

    def __init__(
        self, client: Any, catalog: LibraryCatalog, size: int = LIBRARY_DOCUMENT_CACHE_ITEMS
    ) -> None:
        self._client = client
        self._catalog = catalog
        self._size = max(1, int(size))
        self._lock = threading.Lock()
        self._cache: "OrderedDict[tuple[str, str], Document]" = OrderedDict()
        self.fetched = 0
        self.hits = 0
        self.failures_by_code: dict[str, int] = {}

    def _key(self, item_id: Any) -> tuple[tuple[str, str], Any]:
        meta = self._catalog.meta(item_id)
        if meta is None:
            raise LibraryItemUnknown(str(item_id))
        return (str(getattr(meta, "id", item_id)), str(getattr(meta, "sha256", ""))), meta

    def cached(self, item_id: Any) -> Optional[Document]:
        """The document if it is cached for the item's current sha256; never fetches."""
        try:
            key, _meta = self._key(item_id)
        except LookupError:
            return None
        with self._lock:
            return self._cache.get(key)

    def __call__(self, item_id: Any) -> Document:
        key, meta = self._key(item_id)
        with self._lock:
            document = self._cache.get(key)
            if document is not None:
                self._cache.move_to_end(key)
                self.hits += 1
                return document
        try:
            document = to_document(meta, self._client.fetch_text(meta.id))
        except LibraryError as exc:
            self._failed(str(getattr(exc, "code", "") or LIBRARY_UNAVAILABLE_CODE))
            raise
        except Exception:  # noqa: BLE001  # folded to the library's own declared code
            self._failed("library_bad_response")
            raise LibraryError("library_bad_response") from None
        with self._lock:
            self.fetched += 1
            self._cache[key] = document
            self._cache.move_to_end(key)
            while len(self._cache) > self._size:
                self._cache.popitem(last=False)
        return document

    def _failed(self, code: str) -> None:
        with self._lock:
            self.failures_by_code[code] = self.failures_by_code.get(code, 0) + 1

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "fetched": self.fetched,
                "hits": self.hits,
                "cached": len(self._cache),
                "failures_by_code": dict(self.failures_by_code),
            }


class _ChunkTexts:
    """The raw text of the passages retrieve returned, by ``(item_id, chunk_sha)``.

    Shared across a daemon's typed turns, so ``read_passage`` can open a passage the
    previous answer cited, and the page's reader anchor is matched against the chunk's
    own text rather than its capped, neutralised citation copy. Bounded: the oldest
    entries go first.
    """

    def __init__(self, size: int = LIBRARY_CHUNK_TEXTS) -> None:
        self._size = size
        self._lock = threading.Lock()
        self._texts: "OrderedDict[tuple[str, str], str]" = OrderedDict()

    def __setitem__(self, key: tuple[str, str], value: str) -> None:
        with self._lock:
            self._texts[key] = value
            self._texts.move_to_end(key)
            while len(self._texts) > self._size:
                self._texts.popitem(last=False)

    def get(self, key: tuple[str, str], default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            return self._texts.get(key, default)


@dataclass(eq=False)
class LibraryLane:
    """The library, wired: see :func:`build_library_lane`. Built only when configured.

    No index and no sync (embodiment#107): search goes to the library's retrieve, the
    catalog is listed live on a clock, and documents come from the library's ``/text``.
    """

    #: The GET-only :class:`~embodiment.library.client.LibraryClient`.
    client: Any
    #: The :class:`~embodiment.library.retrieve.RetrieveClient` (``retrieve`` + ``status``).
    retrieve: Any
    catalog: LibraryCatalog
    documents: LibraryDocuments
    #: Set when the daemon closes: the worker's clock stops.
    stop: threading.Event
    chunks: _ChunkTexts
    interval_s: float = LIBRARY_CATALOG_INTERVAL_S
    #: The to-do check's own clock (c8), beside the catalog's.
    todo_interval_s: float = TODO_CHECK_INTERVAL_S
    #: ``url -> Page`` for ``fetch_source`` (:func:`embodiment.library.web.fetch_page`);
    #: ``None``: the tool answers that fetching is not configured.
    fetch: Optional[Callable[[str], Any]] = None


def build_library_lane(
    client: Any,
    retrieve: Any,
    *,
    fetch: Optional[Callable[[str], Any]] = None,
    clock: Callable[[], float] = time.time,
    document_cache: int = LIBRARY_DOCUMENT_CACHE_ITEMS,
) -> LibraryLane:
    """The client, the retrieve client, the live catalog and the one document provider."""
    catalog = LibraryCatalog(client, clock=clock)
    return LibraryLane(
        client=client,
        retrieve=retrieve,
        catalog=catalog,
        documents=LibraryDocuments(client, catalog, size=document_cache),
        stop=threading.Event(),
        chunks=_ChunkTexts(),
        fetch=fetch,
    )


def _text_or_empty(value: object) -> str:
    return value if isinstance(value, str) else ""
