"""What the daemon lends the event inlet (D5 t18; see :mod:`embodiment.arrivals.inlet`).

Small things that touch the daemon's state: whether Gwen has a conversation, the first row
of a conversation a relayed event starts (spec c40), and the first row of a conversation the
operator opens for events (the default conversation, owner decision 2026-12-15). A row is
the daemon's own note, logged with its own ``via``
(:data:`~embodiment.daemon.history.VIA_EVENT`) so the history pane lists the conversation,
which it does only with a user row, and so nothing reads the row as the operator's words.
None of them raises.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment.arrivals.inlet import OPERATOR_ROW_TEXT, conversation_row_text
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


def agent_conversation(history: ConversationHistory, open_agent: Any, conversation: str) -> bool:
    """True when another agent holds *conversation* over the mesh: the mesh lane has it open
    (*open_agent*), or its log names the agent on its rows."""
    if open_agent(conversation) is not None:
        return True
    try:
        found = history.conversation(conversation)
    except OSError:
        return False
    return bool(found and found["conversation"].get("agent"))


def live_conversation(live: Any) -> Optional[str]:
    """The live session's id now, or ``None`` when the daemon has no live conversation."""
    session_id = getattr(live, "session_id", None)
    return str(session_id) if session_id else None


def open_row(state: Any, conversation: str, source: str, kind: str) -> bool:
    """Write the first row of a new conversation; True when the log took it. The inlet calls
    it only when it creates a conversation, never for an event that joins one."""
    return _first_row(state, conversation, conversation_row_text(source, kind))


def open_events_row(state: Any, conversation: str) -> bool:
    """Write the first row of a conversation the operator opened for events."""
    return _first_row(state, conversation, OPERATOR_ROW_TEXT)


def _first_row(state: Any, conversation: str, text: str) -> bool:
    try:
        log = state.open_transcript(conversation)
        failed = len(log.write_errors)
        log.write("user", text, via=VIA_EVENT)
        return len(log.write_errors) == failed
    except (OSError, ValueError, AttributeError):
        return False
