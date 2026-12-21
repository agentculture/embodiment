"""The document index's constants, types and chunking helpers (moved from
:mod:`embodiment.library.index`, which re-exports them)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from embodiment import safe_reason

#: 3 (2026-10-24): each chunk carries two vectors, its content (heading + text, as in
#: version 1) and its content in its item's context (title + heading + text), and
#: scores the better of the two; fragments under MIN_CHUNK_CHARS are not searched.
#: Version 2 used the title-context vector alone and was measured worse on content
#: questions (hit@5 19 -> 16 and 17 -> 11 on the t15 sets, the misses being empty
#: results under the threshold), so it never shipped. An older index re-indexes.
#: 4 (2026-10-24): passages and chunks keep their http(s) links, so a newspaper
#: bullet's source can be followed; an index built before re-indexes to pick them up.
INDEX_VERSION = 4
#: A chunk's text is at most this many characters (passages are joined, not cut,
#: unless one passage alone is longer; then it is split on whitespace).
MAX_CHUNK_CHARS = 1000
CHUNK_SEPARATOR = "\n\n"
#: A chunk shorter than this is a masthead, a date line or a stray heading: it is kept
#: for reading but not searched, unless the item has nothing longer. Measured live on
#: 2026-10-24: every daily paper opens with "Daily newspaper" / "2026-10-24" (10
#: characters), and those mastheads out-ranked every article for a question naming
#: the paper, so the model was handed five dates and no news.
MIN_CHUNK_CHARS = 60
BOOK_KIND = "book"
#: To-do lists are Gwen's checklist (daemon/todos.py), never searchable library text.
TODO_KIND = "todo"
#: Searched when the caller names no kinds. xteink labelled newspapers and documents
#: ``article``; transcripts arrive as ``article`` EPUBs or as ``transcript``; since
#: 2026-10-24 xteink also has a native ``newspaper`` kind, which was indexed but never
#: searched until it was named here (found live: "today's newspaper" found nothing).
#: culture-library (d15) files everything that is not a book or an issue as
#: ``document``, transcripts included: 36 documents, none searched, found live on
#: 2026-10-24 after the repoint.
DEFAULT_KINDS = ("transcript", "article", "newspaper", "document")
MAX_REASON_CHARS = 200
_PASSAGE_FIELDS = ("anchor", "heading", "text", "start_s", "end_s", "speaker", "links")
#: Links kept on one chunk (the union of its passages' links, first seen first).
MAX_CHUNK_LINKS = 20
_META_FIELDS = ("title", "kind", "created_at", "author")

Embed = Callable[[str], Any]


class PassageLike(Protocol):
    """What the index reads from a passage (t2's ``epub.Passage`` satisfies it)."""

    anchor: str
    heading: Optional[str]
    text: str
    start_s: Optional[float]
    end_s: Optional[float]
    speaker: Optional[str]


class IndexRefused(Exception):
    """An item the index will not store; ``code`` is fixed, ``reason`` is scrubbed."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(f"{code}: {reason}" if reason else code)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class Hit:
    item_id: str
    title: str
    kind: str
    created_at: Optional[str]
    anchor: str
    text: str
    score: float
    start_s: Optional[float]
    end_s: Optional[float]
    heading: Optional[str] = None
    #: ``[text, url]`` pairs of the chunk's links (version 4).
    links: tuple = ()


def _links(value: Any) -> list[list[str]]:
    """A passage's links as ``[text, url]`` pairs: http(s) URLs only, deduplicated."""
    out: list[list[str]] = []
    seen: set[str] = set()
    for pair in value or ():
        try:
            text, url = pair
        except (TypeError, ValueError):
            continue
        if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append([str(text or "")[:300], url[:2048]])
    return out


def _reason(value: object) -> str:
    return safe_reason.scrub(str(value))[:MAX_REASON_CHARS]


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _item_id(obj: Any) -> Optional[str]:
    value = _field(obj, "id")
    if value is None or isinstance(value, bool) or str(value) == "":
        return None
    return str(value)


def _identity(meta: Any) -> tuple[str, str]:
    item_id, sha = _item_id(meta), _field(meta, "sha256")
    if item_id is None or not isinstance(sha, str) or not sha:
        raise IndexRefused("bad_item", "an item needs an id and a sha256")
    return item_id, sha


def _meta(obj: Any) -> dict:
    meta = {name: _field(obj, name) for name in _META_FIELDS}
    meta["title"] = str(meta["title"] or "")
    meta["kind"] = str(meta["kind"] or "")
    return meta


def _passage(obj: Any) -> dict:
    record = {name: _field(obj, name) for name in _PASSAGE_FIELDS}
    record["anchor"] = str(record["anchor"] or "")
    record["text"] = str(record["text"] or "")
    record["links"] = _links(record["links"])
    return record


def _split_long(text: str) -> list[str]:
    """Split one over-long passage on whitespace into pieces of <= MAX_CHUNK_CHARS."""
    if len(text) <= MAX_CHUNK_CHARS:
        return [text]
    pieces: list[str] = []
    current = ""
    for word in text.split():
        while len(word) > MAX_CHUNK_CHARS:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(word[:MAX_CHUNK_CHARS])
            word = word[MAX_CHUNK_CHARS:]
        candidate = f"{current} {word}" if current else word
        if len(candidate) > MAX_CHUNK_CHARS:
            pieces.append(current)
            candidate = word
        current = candidate
    if current:
        pieces.append(current)
    return pieces


def _fits(chunk: Optional[dict], heading: Any, piece: str) -> bool:
    if chunk is None or chunk["heading"] != heading:
        return False
    return len(chunk["text"]) + len(CHUNK_SEPARATOR) + len(piece) <= MAX_CHUNK_CHARS


def _add_links(chunk: dict, passage: dict) -> None:
    known = {url for _, url in chunk["links"]}
    for text, url in passage.get("links") or ():
        if url not in known and len(chunk["links"]) < MAX_CHUNK_LINKS:
            chunk["links"].append([text, url])
            known.add(url)


def _chunks(passages: list[dict]) -> list[dict]:
    """Join passages in order, on passage boundaries, up to the cap; a heading starts anew."""
    chunks: list[dict] = []
    current: Optional[dict] = None
    for passage in passages:
        text = passage["text"].strip()
        if not text:
            continue
        for piece in _split_long(text):
            if _fits(current, passage["heading"], piece):
                current["text"] += CHUNK_SEPARATOR + piece  # type: ignore[index]
                if passage["end_s"] is not None:
                    current["end_s"] = passage["end_s"]  # type: ignore[index]
                _add_links(current, passage)  # type: ignore[arg-type]
                continue
            current = {
                "anchor": passage["anchor"],
                "heading": passage["heading"],
                "text": piece,
                "start_s": passage["start_s"],
                "end_s": passage["end_s"],
                "links": [],
            }
            _add_links(current, passage)
            chunks.append(current)
    substantial = [c for c in chunks if len(c["text"]) >= MIN_CHUNK_CHARS]
    return substantial or chunks


def _embed_text(chunk: dict, title: Any = None) -> str:
    """The text a chunk is embedded as: its heading and text, after *title* if given.

    Without a title this is the content view (what the passage says). With its
    item's title it is the context view, which carries what the passage alone does
    not say (which paper, which day, which recording), so a question naming the
    item finds its content.
    """
    lines = [str(x) for x in (title, chunk.get("heading")) if x]
    lines.append(chunk["text"])
    return "\n".join(lines)


def _numeric_vector(value: Any) -> Optional[list[float]]:
    if not isinstance(value, (list, tuple)) or not value:
        return None
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in value):
        return None
    return [float(x) for x in value]


def _cosine(query: list[float], query_norm: float, vec: Any) -> Optional[float]:
    if not isinstance(vec, list) or len(vec) != len(query):
        return None
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        return None
    return sum(a * b for a, b in zip(query, vec)) / (query_norm * norm)


def _valid_item(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("sha256"), str)
        and isinstance(value.get("chunks"), list)
        and isinstance(value.get("passages"), list)
        and isinstance(value.get("meta"), dict)
    )
