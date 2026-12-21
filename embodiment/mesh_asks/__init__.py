"""Open asks Gwen posted to the mesh, the answers that come back, and the bounds on both.

Pure state plus one 0600 JSON file (the store pattern of :mod:`embodiment.daemon.reading`):
no IRC client is imported, inputs are plain values (nick, channel, text, time).

The answer-matching rules (and their account) live in
:mod:`embodiment.mesh_asks.match`: the constants, :class:`Match` and
:func:`match_answer`. The persisted book is :mod:`embodiment.mesh_asks.book`.
Every name is re-exported here.
"""

from __future__ import annotations

from embodiment.mesh_asks.book import (  # noqa: F401  # re-exported
    AskBook,
    Result,
)
from embodiment.mesh_asks.match import (  # noqa: F401  # re-exported
    ANSWERED,
    ASKS_NAME,
    CONTINUATION_S,
    DEFAULT_EXPIRY_S,
    EXPIRED,
    FAILED,
    MAX_ANSWERS_PER_ASK,
    MAX_ASKS_PER_TURN,
    MAX_KEPT_ASKS,
    MAX_MESH_TURNS,
    MAX_OPEN_ASKS,
    MAX_TEXT_CHARS,
    MESH_TURN_WINDOW_S,
    OPEN,
    REFUSE_MESH_TURN,
    REFUSE_OPEN_CAP,
    REFUSE_RATE,
    REFUSE_SAVE,
    REFUSE_TURN_LIMIT,
    RULE_FALLBACK,
    RULE_JUDGED,
    RULE_REPLY_TO,
    RULE_THREAD,
    SYSTEM_SENDER_PREFIX,
    THREAD_PREFIX,
    Match,
    _addresses,
    match_answer,
    thread_name,
)
