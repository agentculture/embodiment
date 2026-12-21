"""The library tools' names, limits, codes and fixed texts (moved from
:mod:`embodiment.library.tools`, which re-exports them)."""

from __future__ import annotations

import re

from embodiment import memory

SEARCH_TOOL = "search_library"
READ_TOOL = "read_passage"

#: ``Citation.source`` for every library citation.
LIBRARY_SOURCE = "library"
#: The ``written-by`` the fence header names for a library entry.
LIBRARY_WRITER = "library"
#: ``Citation.source`` for a hit in Gwen's own past conversations (d8), and the
#: ``written-by`` its fence header names.
CONVERSATION_SOURCE = "conversation"
CONVERSATION_WRITER = "conversations"

#: Cap on a citation's text - the same cap the daemon puts on a recalled source.
SOURCE_TEXT_MAX_CHARS = memory.DEFAULT_MAX_CHARS
#: Cap on a title / kind / anchor / date / item id carried on a citation.
FIELD_MAX_CHARS = memory.PROVENANCE_TEXT_LIMIT
#: ``max_chars`` handed to render_recalled: the passage cap plus the provenance line.
BODY_MAX_CHARS = SOURCE_TEXT_MAX_CHARS + 6 * FIELD_MAX_CHARS

#: The most hits one search may return; a model's ``limit`` is clamped to [1, this].
MAX_LIMIT = 8
DEFAULT_LIMIT = 5
#: Longest query / item id / anchor accepted from the model.
MAX_QUERY_CHARS = 500
MAX_ID_CHARS = memory.HEADER_FIELD_LIMIT
MAX_ANCHOR_CHARS = 256

#: The model's argument was missing, mistyped or too long.
CODE_BAD_ARGUMENTS = "library-bad-arguments"
#: The query could not be embedded (embedder raised or returned nothing).
CODE_EMBED_FAILED = "library-embed-failed"
CODES = frozenset({CODE_BAD_ARGUMENTS, CODE_EMBED_FAILED})

#: Fixed host text: a search with no hit above the threshold.
NO_MATCHES = "No library passage matched."
#: Fixed host text after a dated search that found no item on that day: the newest day the
#: library does hold (of that kind), so "the latest newspaper" can be answered (t19 live,
#: 2026-10-31: asked for today's paper, Gwen fell back to Oct 11-17 search hits while the
#: library held 2026-10-30). The date comes from the catalog, never from the model.
NEWEST_DAY_NOTE = " The newest {what} in the library is dated {day}; search with that date."
#: Fixed host text: no citable passage at that item id and anchor.
NO_PASSAGE = "No citable library passage at that item_id and chunk_sha."
#: Fixed host text after the fence: how to cite.
CITE_HINT = "\nCite a library passage you rely on as [n], using its number above."

_HEADER_NUMBER = re.compile(r"^\[(\d+)\] id=", re.MULTILINE)

_SEARCH_DESCRIPTION = (
    "Search the user's library (documents, daily newspapers, transcripts) by meaning. "
    "Call it BEFORE answering about news or what he read or recorded. "
    "For one day, pass date. Cite as [n]."
)
#: The kinds a model may name; a reader's kind (an issue filed as an article is a
#: newspaper), not the library's raw label.
SEARCH_KINDS = ("newspaper", "transcript", "article", "document", "book")
_DATE_ARG = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_READ_DESCRIPTION = (
    "Read one library passage by item_id and anchor from a search result. "
    "Returns a numbered quoted passage; cite it as [n]."
)


class LibraryToolError(Exception):
    """A library tool refused a call; ``code`` is one of :data:`CODES`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
