"""Where Gwen has read to in a library item: saved positions and the next/heard machine.

The document comes from an injected *provider* (``item_id -> Document``, the shape t2
defines: ``item_id``, ``sha256``, ``title``, ``sections`` of ``heading`` and
``paragraphs``), the clock and the state file are injected too, so this module is pure
logic over one 0600 JSON file (the discipline of :mod:`embodiment.daemon.todos`).

A *unit* is one part of one paragraph of one section: a paragraph over
:data:`MAX_PART_CHARS` is served in several parts split at sentence boundaries, and the
text of every unit is the source text verbatim. The cursor names the NEXT unit to read.
``next`` serves it with an opaque position token; ``heard`` moves the cursor past a unit
only when the token names exactly the cursor's unit, so a stale or skipped-ahead report
can never move the cursor backwards or past what was served. Never raises: failures are
returned as declared codes.
"""

from __future__ import annotations

# isort: off
from embodiment.daemon.reading_types import CODES, CODE_GONE, CODE_NOT_FOUND  # noqa: F401
from embodiment.daemon.reading_types import CODE_UNAVAILABLE, ItemGone, ItemNotFound  # noqa: F401
from embodiment.daemon.reading_types import ItemUnavailable, MAX_PART_CHARS  # noqa: F401
from embodiment.daemon.reading_types import POSITIONS_NAME, _ID, _SENTENCE_END, _SHA  # noqa: F401
from embodiment.daemon.reading_types import _TOKEN, split_parts, valid_item_id  # noqa: F401
from embodiment.daemon.reading_positions import ReadingPositions, _Walk, _token  # noqa: F401
from embodiment.daemon.reading_reader import Reader  # noqa: F401

# isort: on
