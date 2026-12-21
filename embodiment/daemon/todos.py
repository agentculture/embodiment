"""Whether each to-do is done: kept by Gwen, beside the to-dos culture-rules writes (d16).

Operator, 2026-10-24: "I'd like Gwen to generate todos from transcripts, so I can check
them, or ask gwen to check them (or ask about them)"; "We can generate it as
culture-rules workflow"; "Done at Gwen, and event / document sent to culture-rules to
library". So culture-rules keeps writing each recording's action items into Gwen's
memory (``embodiment memory ingest``, record type ``action_item``), and THIS module keeps
only the state the operator changes: open or done, when, and by whom.

One 0600 JSON file under the state directory, written by atomic replace, keyed by the
to-do's memory record id. Never raises: an unreadable file means every to-do reads as
open, and a write that fails is reported to the caller. A to-do whose record is gone
simply has a state nobody reads.

Who marked it is one of :data:`BY_OPERATOR` (a checkbox on the page) or :data:`BY_GWEN`
(Gwen's ``set_todo_done`` tool, which runs only when the operator's own words in that
turn ask for it).
"""

from __future__ import annotations

# isort: off
from embodiment.daemon.todos_states import BY_GWEN, BY_OPERATOR, RESEND_WINDOW_S  # noqa: F401
from embodiment.daemon.todos_states import TODOS_NAME, TodoStates, _BY, _ID  # noqa: F401
from embodiment.daemon.todos_states import _STATE_KEYS, _field, _flipped_since  # noqa: F401
from embodiment.daemon.todos_states import _is_pending, valid_todo_id  # noqa: F401
from embodiment.daemon.todos_tools import CODES, CODE_BAD_ARGUMENTS, LIST_TOOL  # noqa: F401
from embodiment.daemon.todos_tools import NOT_ASKED, NOT_SAVED, NO_TODOS, SET_TOOL  # noqa: F401
from embodiment.daemon.todos_tools import TodoToolError, UNKNOWN_TODO  # noqa: F401
from embodiment.daemon.todos_tools import _LIST_DESCRIPTION, _MARK_ASKS  # noqa: F401
from embodiment.daemon.todos_tools import _SET_DESCRIPTION, _TodoTools, _matches  # noqa: F401
from embodiment.daemon.todos_tools import build_todo_tools, user_asks_to_mark  # noqa: F401

# isort: on


# ── Gwen's two to-do tools (typed turns) ────────────────────────────────────
