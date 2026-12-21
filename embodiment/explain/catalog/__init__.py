"""Markdown catalog for ``embodiment explain <path>``.

Each entry is verbatim markdown. Keys are command-path tuples. The empty tuple
and ``("embodiment",)`` both resolve to the root entry.

Keep bodies self-contained: an agent reading one entry should get enough
context without chaining reads.
"""

from __future__ import annotations

from embodiment.explain.catalog.commands import (
    _CLI,
    _DOCTOR,
    _EXPLAIN,
    _HISTORY,
    _LEARN,
    _MEMORY,
    _OVERVIEW,
    _ROOT_4,
    _WHOAMI,
)
from embodiment.explain.catalog.daemon import _MESH, _START, _STATUS, _STOP, _TUNNEL
from embodiment.explain.catalog.root_a import _ROOT_2
from embodiment.explain.catalog.root_b import _ROOT_1, _ROOT_3

_ROOT = _ROOT_1 + _ROOT_2 + _ROOT_3 + _ROOT_4


ENTRIES: dict[tuple[str, ...], str] = {
    (): _ROOT,
    ("embodiment",): _ROOT,
    ("whoami",): _WHOAMI,
    ("learn",): _LEARN,
    ("explain",): _EXPLAIN,
    ("overview",): _OVERVIEW,
    ("doctor",): _DOCTOR,
    ("cli",): _CLI,
    ("cli", "overview"): _CLI,
    ("history",): _HISTORY,
    ("history", "export"): _HISTORY,
    ("history", "overview"): _HISTORY,
    ("memory",): _MEMORY,
    ("memory", "ingest"): _MEMORY,
    ("memory", "forget"): _MEMORY,
    ("memory", "overview"): _MEMORY,
    ("start",): _START,
    ("stop",): _STOP,
    ("status",): _STATUS,
    ("tunnel",): _TUNNEL,
    ("mesh",): _MESH,
}
