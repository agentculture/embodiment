"""embodiment.daemon.reading.types — the codes, errors and the part splitter of the reading cursor.

Moved out of ``embodiment.daemon.reading`` unchanged; ``reading`` re-exports every name.
"""

from __future__ import annotations

import re
from typing import Any

from embodiment.daemon.text_turns import BYTES_PER_SAMPLE, MAX_SPEAK_AUDIO_BYTES, SAMPLE_RATE_HZ
from embodiment.voice import MAX_AUDIO_S_PER_CHAR

POSITIONS_NAME = "reading-positions.json"


#: A unit must fit one /api/speak answer, so it is derived from that cap (lesson 1): the
#: speak cap's seconds at the most audio a character can need. It was 4000, sized by
#: Voice.speak's text cap, and /api/speak cut such a unit at 120 s while the page reported
#: it heard (code review of #110). 120 s / 0.12 s per character = 1000.
MAX_PART_CHARS = int(
    MAX_SPEAK_AUDIO_BYTES / (SAMPLE_RATE_HZ * BYTES_PER_SAMPLE) / MAX_AUDIO_S_PER_CHAR
)


CODE_NOT_FOUND = "library-item-not-found"


CODE_GONE = "library-item-gone"


CODE_UNAVAILABLE = "library_unavailable"


CODES = frozenset({CODE_NOT_FOUND, CODE_GONE, CODE_UNAVAILABLE})


_ID = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")


_SHA = re.compile(r"^[0-9a-f]{64}$")


_TOKEN = re.compile(r"^([0-9a-f]{12})\.(\d{1,9})\.(\d{1,9})\.(\d{1,9})$")


_SENTENCE_END = re.compile(r"(?<=[.!?…。])\s+")


class ItemNotFound(Exception):
    """Raised by a provider: no such item was ever in the catalog."""


class ItemGone(Exception):
    """Raised by a provider: the item left the catalog."""


class ItemUnavailable(Exception):
    """Raised by a provider: the library cannot be reached right now."""


def valid_item_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def split_parts(text: str, limit: int = MAX_PART_CHARS) -> list[str]:
    """*text* as parts of at most *limit* characters; ``"".join(parts) == text``."""
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        pieces.append(text[start : match.end()])  # whitespace stays with the sentence
        start = match.end()
    pieces.append(text[start:])
    parts: list[str] = []
    current = ""
    for piece in pieces:
        while len(piece) > limit:  # one sentence over the limit: cut at whitespace
            if current:
                parts.append(current)
                current = ""
            cut = piece.rfind(" ", 0, limit)
            cut = limit if cut <= 0 else cut + 1
            parts.append(piece[:cut])
            piece = piece[cut:]
        if len(current) + len(piece) > limit:
            parts.append(current)
            current = ""
        current += piece
    if current:
        parts.append(current)
    return parts
