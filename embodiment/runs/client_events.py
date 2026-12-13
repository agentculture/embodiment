# Cited from the culture-agents reference client (cite, do not import; D5 task t7).
#   source repository: culture-agents (github.com/agentculture/culture-agents)
#   source path:       reference/python-client/control_events.py
#   source commit:     28495b2
# The text between the "cited: begin" and "cited: end" markers is the original's, byte for byte;
# tests/test_runs_client_cited.py fails when it drifts from the pinned hash.
# Cited together with client.py; the two do not import each other.
"""Follow a run's events and resume, over ``ControlClient.read_events``. Standard library only.

CITE THIS FILE WITH ``control_client.py``, DO NOT IMPORT EITHER. Both files are cited together
(see ``README.md``). The cited part is between the ``cited: begin`` and ``cited: end`` lines;
this docstring is the original's own. It needs a client with ``read_events`` and ``show``.
"""

# --- cited: begin ---
import time
from collections.abc import Callable, Iterator
from typing import Any

TERMINAL_STATES = frozenset(
    {"succeeded", "failed", "cancelled", "timed_out", "unanswered", "unknown"}
)
POLL = 0.5
PAGE = 50


class EventGap(Exception):
    """The core returned an event whose cursor is not the one after the last: events are missing."""

    def __init__(self, expected: int, got: int) -> None:
        super().__init__(f"expected the event with cursor {expected}, the core sent {got}")
        self.expected = expected
        self.got = got


def _is_terminal(event: dict[str, Any]) -> bool:
    data = event.get("data")
    return (
        event.get("kind") == "run.state"
        and isinstance(data, dict)
        and (data.get("to") in TERMINAL_STATES)
    )


def follow_events(
    client: Any,
    run_id: str,
    after: int = 0,
    *,
    limit: int = PAGE,
    poll: float = POLL,
    max_idle: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[dict[str, Any]]:
    """Yield the events of ``run_id`` with cursor > ``after``, each once and in order.

    It reads pages until the run's terminal ``run.state`` event, then ends. While a live run has
    nothing new it waits ``poll`` seconds and asks again; ``max_idle`` (None: no limit) ends the
    follow after that many empty reads in a row. A cursor that skips raises ``EventGap``.

    To resume after any break (a ``CoreUnavailable`` from the client, a stop of the caller's
    own), call it again with ``after`` set to the ``cursor`` of the last event it yielded.
    """
    cursor, idle = after, 0
    while True:
        page = client.read_events(run_id, cursor, limit)
        for event in page["events"]:
            cursor = _next_cursor(cursor, event)
            yield event
            if _is_terminal(event):
                return
        idle = 0 if page["events"] else idle + 1
        step = _after_page(client, run_id, page, cursor, idle, max_idle)
        if step == _END:
            return
        if step == _WAIT:
            sleep(poll)


_END, _WAIT, _MORE = "end", "wait", "more"


def _after_page(
    client: Any, run_id: str, page: dict[str, Any], cursor: int, idle: int, max_idle: int | None
) -> str:
    """What to do after a page with no terminal event: read on at once, wait, or end."""
    if page["events"]:
        return _MORE if page["more"] else _WAIT
    if _finished(client.show(run_id), cursor) or _idle_out(idle, max_idle):
        return _END
    return _WAIT


def _next_cursor(cursor: int, event: dict[str, Any]) -> int:
    """The event's cursor, which must be the one after ``cursor``; ``EventGap`` otherwise."""
    if event["cursor"] != cursor + 1:
        raise EventGap(cursor + 1, event["cursor"])
    return int(event["cursor"])


def _idle_out(idle: int, max_idle: int | None) -> bool:
    """True when ``max_idle`` empty reads in a row have been reached."""
    return max_idle is not None and idle >= max_idle


def _finished(run: dict[str, Any], cursor: int) -> bool:
    """True when the run is terminal and every event of it has been read."""
    return bool(run.get("terminal")) and run.get("cursor", 0) <= cursor


# --- cited: end ---
