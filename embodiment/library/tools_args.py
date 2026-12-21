"""The library tools' argument checks and result rendering (moved from
:mod:`embodiment.library.tools`)."""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from embodiment import memory
from embodiment.library.days import item_day, item_kind
from embodiment.library.tools_citation import (
    LINKS_MAX_CHARS,
    Citation,
    CitationCollector,
    citation_record,
)
from embodiment.library.tools_common import (
    _DATE_ARG,
    _HEADER_NUMBER,
    BODY_MAX_CHARS,
    CITE_HINT,
    CODE_BAD_ARGUMENTS,
    MAX_ID_CHARS,
    MAX_LIMIT,
    SEARCH_KINDS,
    LibraryToolError,
)


def _render(
    collector: CitationCollector, citations: list[Citation], max_chars: int = BODY_MAX_CHARS
) -> str:
    """The fenced tool result, each entry numbered by its collector position."""
    numbers = [collector.add(c) for c in citations]
    budget = max_chars + LINKS_MAX_CHARS + len("\nlinks: ")
    rendered = memory.render_recalled([citation_record(c) for c in citations], max_chars=budget)

    def renumber(match: re.Match[str]) -> str:
        return f"[{numbers[int(match.group(1)) - 1]}] id="

    return _HEADER_NUMBER.sub(renumber, rendered) + CITE_HINT


def _text_arg(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise LibraryToolError(CODE_BAD_ARGUMENTS)
    return value.strip()


def _limit_arg(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LibraryToolError(CODE_BAD_ARGUMENTS)
    return min(MAX_LIMIT, max(1, value))


def _date_arg(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _DATE_ARG.match(value.strip()):
        raise LibraryToolError(CODE_BAD_ARGUMENTS)
    return value.strip()


def _kind_arg(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value.strip().lower() not in SEARCH_KINDS:
        raise LibraryToolError(CODE_BAD_ARGUMENTS)
    return value.strip().lower()


def _where(day: Optional[str], kind: Optional[str]) -> Optional[Callable[[dict], bool]]:
    """An item filter for a named day and/or a reader's kind, or None for neither."""
    if day is None and kind is None:
        return None

    def keep(meta: dict) -> bool:
        if day is not None and item_day(meta) != day:
            return False
        return kind is None or item_kind(meta) == kind

    return keep


def _item_id_arg(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return _text_arg(value, MAX_ID_CHARS)


#: Fixed host text: the search could not run. ``{code}`` is a declared LibraryError code.
COULD_NOT_SEARCH = "The library could not be searched ({code})."


#: Fixed host text before the fence: retrieve applies no similarity floor, so a
#: result is the library's best passages for the query and never a confirmed match.
BEST_PASSAGES_NOTE = (
    "These are the library's best passages for the query, not confirmed matches; "
    "check each one before relying on it.\n"
)


_NORMAL_SPACE = re.compile(r"\s+")


def _normal(text: str) -> str:
    return _NORMAL_SPACE.sub(" ", text).strip()


#: A retrieved chunk shorter than this matches only a paragraph equal to it (normalised).
MIN_MATCH_CHARS = 40


#: The leading / trailing characters of a longer chunk that may locate its paragraph.
EDGE_CHARS = 60


def paragraph_matches(paragraph: str, chunk: str) -> bool:
    """Does one ``/text`` paragraph belong to a retrieved *chunk*? Whitespace-normalised:
    the paragraph inside the chunk (8+ characters), the chunk inside the paragraph, or
    the chunk's first or last 60 characters inside it. The daemon's reader anchor uses
    the same test, so a citation opens where ``read_passage`` reads."""
    para = _normal(paragraph)
    wanted = _normal(chunk)
    if not para or not wanted:
        return False
    if len(wanted) < MIN_MATCH_CHARS:
        # A fragment (a title chunk, a 21-character tail) sits inside unrelated paragraphs
        # too, so it never matches by being found inside one; a paragraph wholly inside
        # the fragment still does (review of #107).
        return para == wanted or (len(para) >= 8 and para in wanted)
    return (
        (len(para) >= 8 and para in wanted)
        or wanted in para
        or (
            len(wanted) > EDGE_CHARS
            and (wanted[:EDGE_CHARS] in para or wanted[-EDGE_CHARS:] in para)
        )
    )
