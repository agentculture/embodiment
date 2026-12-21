"""The library tools' citations and the collector of them (moved from
:mod:`embodiment.library.tools`)."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any, Optional

from embodiment import memory
from embodiment.library.tools.common import (
    CONVERSATION_SOURCE,
    CONVERSATION_WRITER,
    FIELD_MAX_CHARS,
    LIBRARY_SOURCE,
    LIBRARY_WRITER,
    MAX_ID_CHARS,
    SOURCE_TEXT_MAX_CHARS,
)


@dataclass(frozen=True)
class Citation:
    """One library source of a reply, every text field already neutralised and capped."""

    source: str
    item_id: str
    title: str
    kind: str
    date: str
    anchor: str
    start: Optional[float]
    end: Optional[float]
    text: str
    #: The web address of a fetched source (d: newsletter sources), else "".
    link: str = ""
    #: ``[text, url]`` links the passage carries, so the model can follow them.
    links: tuple = ()
    #: Which retrieved chunk this is (retrieve-backed citations); ``None`` otherwise.
    chunk_no: Optional[int] = None
    #: The chunk's content hash; with ``item_id`` it identifies a retrieved passage.
    chunk_sha: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CitationCollector:
    """A turn's library citations, in the order the model was shown them.

    Position ``i`` (0-based) is the citation the model sees as ``[i+1]``, so
    :meth:`sources` is what the daemon attaches to the reply.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._citations: list[Citation] = []
        self._index: dict[tuple[str, str, str], int] = {}
        self._library_text = False

    def add(self, citation: Citation) -> int:
        """Record *citation*; return its 1-based number (a repeat keeps its number)."""
        if citation.chunk_sha:
            key = (citation.item_id, citation.chunk_sha, "")
        else:
            key = (citation.item_id, citation.anchor, citation.text)
        with self._lock:
            self._library_text = True
            if key not in self._index:
                self._citations.append(citation)
                self._index[key] = len(self._citations)
            return self._index[key]

    def mark_library_text(self) -> None:
        """Say this turn's prompt holds library-derived text that is not a citation.

        The daemon calls it when the previous answer's sources are named to this
        turn, or when the window carries a reply built from library text (review of
        PR #98, 2026-10-24): the write guard must see that text as in context.
        """
        with self._lock:
            self._library_text = True

    @property
    def citations(self) -> tuple[Citation, ...]:
        with self._lock:
            return tuple(self._citations)

    @property
    def library_text_in_context(self) -> bool:
        """True once any library text was rendered into this turn's prompt."""
        with self._lock:
            return self._library_text

    def sources(self) -> list[dict[str, Any]]:
        """The citations as plain dicts, ``[n]`` at index ``n-1``."""
        return [c.to_dict() for c in self.citations]


def _clean(value: Any, limit: int) -> str:
    """One citation field through memory's sanitiser, on one line, capped."""
    if value is None:
        return ""
    return " ".join(memory.neutralise_source_text(value, limit).split())


def _seconds(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _clean_links(value: Any) -> tuple:
    out = []
    for pair in value or ():
        try:
            text, url = pair
        except (TypeError, ValueError):
            continue
        if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
            out.append((_clean(text, FIELD_MAX_CHARS), url[:2048]))
    return tuple(out[:20])


def _citation(meta: dict[str, Any], passage: dict[str, Any]) -> Citation:
    return Citation(
        source=LIBRARY_SOURCE,
        item_id=_clean(meta.get("item_id"), MAX_ID_CHARS),
        title=_clean(meta.get("title"), FIELD_MAX_CHARS),
        kind=_clean(meta.get("kind"), FIELD_MAX_CHARS),
        date=_clean(meta.get("created_at"), FIELD_MAX_CHARS),
        anchor=_clean(passage.get("anchor"), FIELD_MAX_CHARS),
        start=_seconds(passage.get("start_s")),
        end=_seconds(passage.get("end_s")),
        text=memory.neutralise_source_text(passage.get("text") or "", SOURCE_TEXT_MAX_CHARS),
        links=_clean_links(passage.get("links")),
    )


def _hit_citation(hit: Any) -> Citation:
    meta = {
        "item_id": getattr(hit, "item_id", None),
        "title": getattr(hit, "title", None),
        "kind": getattr(hit, "kind", None),
        "created_at": getattr(hit, "created_at", None),
    }
    passage = {
        "anchor": getattr(hit, "anchor", None),
        "start_s": getattr(hit, "start_s", None),
        "end_s": getattr(hit, "end_s", None),
        "text": getattr(hit, "text", None),
        "links": getattr(hit, "links", ()),
    }
    return _citation(meta, passage)


def replace_source(citation: Citation, source: str) -> Citation:
    """*citation* from another source (a past conversation's, d8); fields unchanged."""
    return Citation(**{**asdict(citation), "source": source})


#: The links line's own budget, beyond the passage text's: whole links only, never a
#: URL cut mid-string -- a cut URL is not one the item lists, so fetch_source would
#: refuse it (review of PR #102). A link that does not fit is left out, not shortened.
LINKS_MAX_CHARS = 700


def _links_line(links: tuple) -> str:
    out: list[str] = []
    used = 0
    for text, url in links:
        entry = f"{text or 'link'} <{url}>"
        if used + len(entry) + 2 > LINKS_MAX_CHARS:
            continue
        out.append(entry)
        used += len(entry) + 2
    return "; ".join(out)


def citation_record(citation: Citation) -> dict[str, Any]:
    """*citation* as the record shape :func:`embodiment.memory.render_recalled` renders.

    The provenance line and the passage both go in ``text``, so both are quoted
    body lines; only the id, the writer and the date reach the restricted header.
    """
    conversation = citation.source == CONVERSATION_SOURCE
    parts = [
        ("conversation" if conversation else "library", citation.kind),
        ("title", citation.title),
        ("date", citation.date),
        ("anchor", citation.anchor),
    ]
    if citation.start is not None:
        parts.append(("at", f"{citation.start:g}s"))
    provenance = " | ".join(f"{k}: {v}" for k, v in parts if v)
    if citation.link:
        provenance = (
            f"{provenance} | url: {citation.link}" if provenance else f"url: {citation.link}"
        )
    body = citation.text
    listed = _links_line(citation.links)
    if listed:
        body = f"{body}\nlinks: {listed}"
    return {
        "id": citation.item_id or "web",
        "added_by": CONVERSATION_WRITER if conversation else LIBRARY_WRITER,
        "created": citation.date,
        "text": f"{provenance}\n{body}",
    }


def _chunk_citation(passage: Any, date: Any = "") -> Citation:
    return Citation(
        source=LIBRARY_SOURCE,
        item_id=_clean(passage.item_id, MAX_ID_CHARS),
        title=_clean(passage.title, FIELD_MAX_CHARS),
        kind=_clean(passage.kind, FIELD_MAX_CHARS),
        date=_clean(date, FIELD_MAX_CHARS),
        anchor=_clean(f"chunk {passage.chunk_no}", FIELD_MAX_CHARS),
        start=None,
        end=None,
        text=memory.neutralise_source_text(passage.text or "", SOURCE_TEXT_MAX_CHARS),
        chunk_no=int(passage.chunk_no),
        chunk_sha=_clean(passage.chunk_sha, FIELD_MAX_CHARS),
    )
