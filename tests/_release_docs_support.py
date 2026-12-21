"""Shared fakes, helpers and fixtures of the ``test_release_docs`` test parts."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from embodiment.explain.catalog import ENTRIES

_REPO_ROOT = Path(__file__).resolve().parent.parent


_README_PATH = _REPO_ROOT / "README.md"


#: The one sentence both surfaces must carry, verbatim: this package is
#: software presence, and the body belongs to ``reachy-mini-cli``.
BOUNDARY_SENTENCE = "software presence, not a body"


#: The sibling whose name this package must not overclaim, and the layer of
#: its that collides with this package's name (constraint C2).
NAME_COLLISION = ("reachy-mini-cli", "agent embody")


#: What v1 does NOT ship. Each phrase must appear, lower-cased, in the
#: ``## Not yet`` section of both surfaces.
NOT_YET = (
    "other tools",
    "vision",
    "a face",
    "live realtime voice",
    "speech-to-speech",
    "robot relay",
    "english voice",
    "value",
)


#: Shipped on this branch (Access verifier, semantic recall) and so dropped from
#: the not-yet list: no item of that section may be headed by either again.
SHIPPED_NOT_LISTED = (
    "cloudflare access",
    "semantic recall",
    "phone voice",
    # 33 transcripts were in the library on 2026-10-24 and retrieval was measured.
    "transcripts in the library",
)


#: Still unmeasured at this release; the README status must say so, by name.
STILL_UNMEASURED = (
    "provisional",
    "follow-up window",
    "webm",
    "recall-gemma2",
)


#: t18's published recall measurement (t23 acted on it). The README Status
#: cites it by name and quotes the numbers it changed, with their n.
RECALL_RESULTS_FILE = "docs/live-test-results/2026-10-23-recall-gemma2.md"


#: The tools the daemon binds: ``remember`` (``d7``) and ``forget`` (``d8``),
#: plus ``search_library`` and ``read_passage`` on typed turns when a library is
#: configured (gwen-is-pocketchat t11/t13), and ``search_conversations`` over her
#: own settled conversations (deviation d8). Both surfaces must name all five, in
#: the same ``## Not yet`` section that used to say the registry was empty.
TOOLS_BOUND = (
    "remember",
    "forget",
    "search_library",
    "read_passage",
    "read_item",
    "fetch_source",
    "search_conversations",
    "list_todos",
    "set_todo_done",
    "ask_culture",
    # D5 (0.27.0): chosen silence and the four run tools, offered on the operator's own turns.
    "stay_silent",
    "start_run",
    "stop_run",
    "steer_run",
    "answer_run",
)


#: The library cycle's names, which README and the explain root must both carry.
LIBRARY_TERMS = (
    "culture-library",
    "get-only",  # the catalog client is still GET-only
    "one retrieve POST",  # and the retrieve client's single request says so
    "write guard",
    "EMBODIMENT_LIBRARY_URL",
    "EMBODIMENT_LIBRARY_KEY",
    "chat-first",
)


#: Where t21 — the human acceptance run — publishes latency as measured.
T21_RESULT_FILE = "docs/live-test-results/2026-09-22-t21-acceptance.md"


def _section(text: str, heading: str) -> str:
    """The body of the ``## <heading>`` section of *text*, up to the next ``## ``."""
    start = text.index(f"## {heading}")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


@pytest.fixture(scope="module")
def readme() -> str:
    return _README_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def explain_root() -> str:
    return ENTRIES[()]


# --- embodiment#107 (0.23.0): the library is queried, not copied -------------

PROBE_DAY = "2026-10-26"


READING_TERMS = ("/api/reading", "reading-positions.json", "/api/rag/retrieve")


#: The 0.24.0 branch's names, which README and the explain root must both carry:
#: personas, model choice, the translator, spark-gwen, English text-only, and
#: that a newly linked server can read Gwen's memory.
PERSONA_MESH_TERMS = (
    "personas",
    "model choice",
    "translator",
    "spark-gwen",
    "english is text-only",
    "a newly linked server can read gwen's memory",
)


_INLET_CODE_RE = re.compile(r"`((?:http|inlet)-[a-z-]+)`")


# --- D5 (0.27.0): what the release says it is, and what it does not claim -----------

#: The still strip is built (t23) and off by default: each surface names it and its switch, and
#: none still says it is not built.
STRIP_NAME = "the still strip"


STRIP_SWITCH = "EMBODIMENT_CONTEXT_STRIP"


def _flat(text: str) -> str:
    return " ".join(text.lower().split())
