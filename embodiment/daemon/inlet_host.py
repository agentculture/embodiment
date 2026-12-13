"""What the daemon lends the event inlet (D5 t18; see :mod:`embodiment.arrivals.inlet`).

Two small things that touch the daemon's state: whether Gwen has a conversation, and the
first row of a conversation a relayed event starts (spec c40). The row is the daemon's own
note, logged with its own ``via`` (:data:`~embodiment.daemon.history.VIA_EVENT`) so the
history pane lists the conversation, which it does only with a user row, and so nothing
reads the row as the operator's words. Neither raises.
"""

from __future__ import annotations

from typing import Any

from embodiment.arrivals.inlet import conversation_row_text
from embodiment.daemon.history import VIA_EVENT, ConversationHistory

#: The source named in a degradation the inlet records.
INLET_SOURCE = "inlet"


def conversation_exists(history: ConversationHistory, live: Any, conversation: str) -> bool:
    """True when *conversation* is the live session or has a log in the history."""
    if conversation and conversation == getattr(live, "session_id", None):
        return True
    try:
        return history.conversation(conversation) is not None
    except OSError:
        return False


def open_row(state: Any, conversation: str, source: str, kind: str) -> bool:
    """Write the first row of a new conversation; True when the log took it."""
    try:
        log = state.open_transcript(conversation)
        failed = len(log.write_errors)
        log.write("user", conversation_row_text(source, kind), via=VIA_EVENT)
        return len(log.write_errors) == failed
    except (OSError, ValueError, AttributeError):
        return False
