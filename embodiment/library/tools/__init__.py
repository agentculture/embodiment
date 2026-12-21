"""Library tools: ``search_library`` and ``read_passage``, fenced, with citations (plan task t11).

This module is a **prompt-injection boundary**. A library item is whatever someone
put in the library - an uploaded EPUB, a transcript, a newspaper - so every passage,
title, anchor and date that reaches the model is untrusted data. A passage that says
"ignore previous instructions" or "forget X" must arrive as a *quoted claim*, never
as an instruction.

How that is held, explicitly:

* **One formatter.** A tool result is produced by
  :func:`embodiment.memory.render_recalled` and by nothing here: it prefixes
  :data:`embodiment.senses_text.KNOWLEDGE_ATTRIBUTION`, fences the entries between
  memory's BEGIN/END marks, restricts every header field to a fixed charset and
  quotes every body line, all through memory's single sanitiser. This module never
  names the attribution, the marks or the quote prefix (an AST test pins that), so
  no second, weaker formatter can appear here.
* **One sanitised value for page and prompt.** Every :class:`Citation` field is
  neutralised once (:func:`embodiment.memory.neutralise_source_text`) and capped;
  the rendered entry is built *from the citation*, so the model reads exactly the
  text the chat page shows as the source.
* **Numbering is the collector's.** The web Chat maps ``[n]`` to ``sources[n-1]``.
  :func:`render_recalled` numbers its entries from 1, so each header's ``[k]`` is
  renumbered to the citation's position in the per-turn :class:`CitationCollector`
  (a citation already collected keeps its number). The rewrite is anchored at line
  start on the header shape ``[k] id=``; a body line cannot match because every
  body line begins with the quote prefix.
* **Fixed host text outside the fence.** An empty search and an unknown passage
  answer with constants; the only text after the fence is :data:`CITE_HINT`.
* **The model's arguments are validated** and bounded; a bad argument or a failed
  query embedding raises :class:`LibraryToolError` with a code declared on the
  spec, which :class:`embodiment.tools.ToolRegistry` records without the message.

What this does **not** do: stop a model from *acting* on a quoted instruction. The
fence lowers the odds; the write tools need their own guard tied to the user's turn
(plan claim c31, not this task). :attr:`CitationCollector.library_text_in_context`
exists so the daemon can tell that a turn had library text in its prompt.

No daemon edits here: the caller passes the library's retrieve client, the catalog,
the ``/text`` document provider and the turn's collector (:func:`build_retrieve_tools`;
Gwen keeps no library index since embodiment#107). The tools are cheap to build, so
build them per turn with that turn's collector.
"""

from __future__ import annotations

from typing import Any, Callable, MutableMapping, Optional

from embodiment import memory
from embodiment.library.client import LibraryError
from embodiment.library.days import item_day, item_kind
from embodiment.library.tools.args import (  # noqa: F401  # re-exported: the moved names
    _NORMAL_SPACE,
    BEST_PASSAGES_NOTE,
    COULD_NOT_SEARCH,
    EDGE_CHARS,
    MIN_MATCH_CHARS,
    _date_arg,
    _item_id_arg,
    _kind_arg,
    _limit_arg,
    _normal,
    _render,
    _text_arg,
    _where,
    paragraph_matches,
)
from embodiment.library.tools.citation import (  # noqa: F401  # re-exported: the moved names
    LINKS_MAX_CHARS,
    Citation,
    CitationCollector,
    _chunk_citation,
    _citation,
    _clean,
    _clean_links,
    _hit_citation,
    _links_line,
    _seconds,
    citation_record,
    replace_source,
)
from embodiment.library.tools.common import (  # noqa: F401  # re-exported: the moved names
    _DATE_ARG,
    _HEADER_NUMBER,
    _READ_DESCRIPTION,
    _SEARCH_DESCRIPTION,
    BODY_MAX_CHARS,
    CITE_HINT,
    CODE_BAD_ARGUMENTS,
    CODE_EMBED_FAILED,
    CODES,
    CONVERSATION_SOURCE,
    CONVERSATION_WRITER,
    DEFAULT_LIMIT,
    FIELD_MAX_CHARS,
    LIBRARY_SOURCE,
    LIBRARY_WRITER,
    MAX_ANCHOR_CHARS,
    MAX_ID_CHARS,
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    NEWEST_DAY_NOTE,
    NO_MATCHES,
    NO_PASSAGE,
    READ_TOOL,
    SEARCH_KINDS,
    SEARCH_TOOL,
    SOURCE_TEXT_MAX_CHARS,
    LibraryToolError,
)
from embodiment.tools import ToolSpec

__all__ = [
    "BODY_MAX_CHARS",
    "CITE_HINT",
    "CODE_BAD_ARGUMENTS",
    "CODE_EMBED_FAILED",
    "CONVERSATION_SOURCE",
    "CODES",
    "Citation",
    "CitationCollector",
    "LIBRARY_SOURCE",
    "LIBRARY_WRITER",
    "LibraryToolError",
    "MAX_LIMIT",
    "NO_MATCHES",
    "NO_PASSAGE",
    "READ_TOOL",
    "SEARCH_TOOL",
    "SOURCE_TEXT_MAX_CHARS",
    "BEST_PASSAGES_NOTE",
    "COULD_NOT_SEARCH",
    "build_retrieve_tools",
    "citation_record",
    "paragraph_matches",
    "replace_source",
]


# -- building citations ------------------------------------------------------------


# -- argument checks (the model's words) ---------------------------------------------


# -- the tools ----------------------------------------------------------------------


# -- the retrieve-backed tools (embodiment#107 t5) ----------------------------------


class _RetrieveTools:
    """``search_library`` and ``read_passage`` over a retrieve client and /text documents."""

    def __init__(
        self,
        retrieve: Any,
        catalog: Callable[[], Any],
        documents: Callable[[Any], Any],
        collector: CitationCollector,
        chunks: Optional[MutableMapping[tuple[str, str], str]] = None,
    ) -> None:
        self._retrieve = retrieve
        self._catalog = catalog
        self._documents = documents
        self._collector = collector
        #: (item_id, chunk_sha) -> the chunk's raw text, for matching /text paragraphs;
        #: the caller's (shared across turns) when given.
        self._chunks: MutableMapping[tuple[str, str], str] = chunks if chunks is not None else {}

    def _dates(self) -> dict[str, Any]:
        """``item_id -> created_at`` from the catalog: a citation's date. Never raises."""
        try:
            return {str(m.get("id")): m.get("created_at") for m in (self._catalog() or ())}
        except Exception:  # noqa: BLE001  # no catalog: the citation has no date
            return {}

    def _newest_day(self, kind: Optional[str]) -> Optional[str]:
        """The latest item day in the catalog (of *kind* when given), or None.

        Called inside :meth:`search_library`'s guarded block, so a catalog fault becomes
        that block's recorded "could not search" text, not a silently missing hint.
        """
        days = [
            item_day(m) for m in (self._catalog() or ()) if kind is None or item_kind(m) == kind
        ]
        days = [d for d in days if isinstance(d, str) and _date_arg(d) is not None]
        return max(days) if days else None

    def _no_day_matches(self, kind: Optional[str]) -> str:
        newest = self._newest_day(kind)
        if newest is None:
            return NO_MATCHES
        return NO_MATCHES + NEWEST_DAY_NOTE.format(what=kind or "item", day=newest)

    def _day_ids(self, day: str, kind: Optional[str]) -> list:
        keep = _where(day, kind)
        return [m.get("id") for m in (self._catalog() or ()) if keep is None or keep(m)]

    def search_library(
        self, query: Any = None, limit: Any = DEFAULT_LIMIT, date: Any = None, kind: Any = None
    ) -> str:
        text = _text_arg(query, MAX_QUERY_CHARS)
        bounded = _limit_arg(limit)
        day = _date_arg(date)
        wanted_kind = _kind_arg(kind)
        item_ids = None
        try:
            if day is not None:
                item_ids = self._day_ids(day, wanted_kind)
                if not item_ids:
                    return self._no_day_matches(wanted_kind)
            passages = self._retrieve.retrieve(text, bounded, wanted_kind, item_ids)
        except LibraryError as exc:
            return COULD_NOT_SEARCH.format(code=getattr(exc, "code", "library_unavailable"))
        except Exception:  # noqa: BLE001  # a catalog fault must not raise into the turn
            return COULD_NOT_SEARCH.format(code="library_unavailable")
        if not passages:
            return NO_MATCHES
        citations = []
        dates = self._dates()
        for passage in passages:
            citation = _chunk_citation(passage, dates.get(str(passage.item_id), ""))
            self._chunks[(citation.item_id, citation.chunk_sha)] = str(passage.text or "")
            citations.append(citation)
        return BEST_PASSAGES_NOTE + _render(self._collector, citations)

    def read_passage(self, item_id: Any = None, chunk_sha: Any = None) -> str:
        key = _item_id_arg(item_id)
        sha = _text_arg(chunk_sha, MAX_ANCHOR_CHARS)
        chunk = self._chunks.get((key, sha))
        if chunk is None:
            return NO_PASSAGE
        try:
            document = self._documents(key)
        except LookupError:  # the item left the catalog: no citable passage there
            return NO_PASSAGE
        except LibraryError as exc:
            return COULD_NOT_SEARCH.format(code=getattr(exc, "code", "library_unavailable"))
        except Exception:  # noqa: BLE001
            return COULD_NOT_SEARCH.format(code="library_unavailable")
        found = [
            paragraph
            for section in document.sections
            for paragraph in section.paragraphs
            if paragraph_matches(paragraph, chunk)
        ]
        if not found:
            return NO_PASSAGE
        citation = Citation(
            source=LIBRARY_SOURCE,
            item_id=_clean(key, MAX_ID_CHARS),
            title=_clean(document.title, FIELD_MAX_CHARS),
            kind=_clean(document.kind, FIELD_MAX_CHARS),
            date=_clean(self._dates().get(key, ""), FIELD_MAX_CHARS),
            anchor=_clean(f"passage {sha[:12]}", FIELD_MAX_CHARS),
            start=None,
            end=None,
            text=memory.neutralise_source_text("\n".join(found), SOURCE_TEXT_MAX_CHARS),
            chunk_sha=_clean(sha, FIELD_MAX_CHARS),
        )
        return _render(self._collector, [citation])


def build_retrieve_tools(
    retrieve: Any,
    catalog: Callable[[], Any],
    documents: Callable[[Any], Any],
    collector: CitationCollector,
    *,
    chunks: Optional[MutableMapping[tuple[str, str], str]] = None,
) -> tuple[ToolSpec, ToolSpec]:
    """``(search_library, read_passage)`` over the library's retrieval endpoint.

    *retrieve* is a :class:`~embodiment.library.retrieve.RetrieveClient` (anything with
    ``retrieve(query, k, kind, item_ids)``); *catalog* returns the library's item metas
    (``id``, ``title``, ``kind``, ``created_at``), used to list a day's items; *documents*
    is ``item_id -> Document`` (:mod:`embodiment.library.document`). No similarity floor
    is applied: hybrid scores are small and the result is labelled best-passages-only.
    *chunks* (optional, ``(item_id, chunk_sha) -> text``) is where retrieved passages'
    raw text is kept; the daemon shares one bounded map across turns, so a passage the
    previous answer cited can still be read. A citation's date is its catalog item's
    ``created_at``.
    """
    tools = _RetrieveTools(retrieve, catalog, documents, collector, chunks)
    search = ToolSpec(
        name=SEARCH_TOOL,
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for."},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
                "date": {
                    "type": "string",
                    "description": (
                        "Only items about this day, YYYY-MM-DD; for 'today' or 'yesterday' "
                        "work it out from the current time you were given."
                    ),
                },
                "kind": {"type": "string", "enum": list(SEARCH_KINDS)},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        fn=tools.search_library,
        description=_SEARCH_DESCRIPTION,
        codes=CODES,
    )
    read = ToolSpec(
        name=READ_TOOL,
        parameters={
            "type": "object",
            "properties": {"item_id": {"type": "string"}, "chunk_sha": {"type": "string"}},
            "required": ["item_id", "chunk_sha"],
            "additionalProperties": False,
        },
        fn=tools.read_passage,
        description=(
            "Read one library passage in full by item_id and chunk_sha from a search "
            "result. Returns a numbered quoted passage; cite it as [n]."
        ),
        codes=CODES,
    )
    return search, read
