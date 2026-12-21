"""embodiment.daemon.arrival_turns_types — the constants, records and cap of arrival turns.

Moved out of ``embodiment.daemon.arrival_turns`` unchanged; ``arrival_turns`` re-exports every name.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from embodiment.arrivals.store import NORMAL, URGENT
from embodiment.daemon import history
from embodiment.daemon.arrival_fence import ARRIVAL_ID, CONVERSATION_ID, MAX_ARRIVALS_PER_TURN
from embodiment.silence import STAY_SILENT_TOOL_NAME

#: The switch. Unset is OFF (owner decision, 2026-12-15); ``on``, ``1``, ``true`` or ``yes``
#: turns daemon-started turns on, and any other word is off. While off, arrivals are still
#: stored and still enter the operator's next completion: only the turns Gwen starts
#: herself do not happen (c46, h34).
ENV_PROACTIVE_TURNS = "EMBODIMENT_PROACTIVE_TURNS"


_OFF_WORDS = frozenset({"0", "off", "false", "no"})


#: The words that turn it on: those of the daemon's other flags (``_env_flag``).
_ON_WORDS = frozenset({"1", "true", "yes", "on"})


#: The cap on daemon-started turns, modelled on the mesh's (``MAX_MESH_TURNS`` = 6 per
#: 600 s, embodiment/mesh_asks.py: "a looping peer must not drive Gwen's model at its own
#: pace"). Counted across every conversation: a flood of arrivals cannot make her talk
#: without end. An arrival the cap holds back stays stored and unread.
MAX_ARRIVAL_TURNS = 6


ARRIVAL_TURN_WINDOW_S = 600.0


#: How often one arrival may start a completion that ends empty or fails before the
#: daemon stops trying (in memory: a restart tries again). It still enters the
#: operator's next completion.
MAX_ARRIVAL_TURN_ATTEMPTS = 2


#: How often the worker looks without a kick (a kick comes with each new arrival).
ARRIVAL_TURN_POLL_S = 1.0


#: With no conversation to continue, how long before the daemon asks for one again (one
#: degradation per outage, not one a second). A choice, not a measurement.
ARRIVAL_TURN_RETRY_S = 30.0


#: The pause after a tick that raised, before the worker looks again. A choice.
ARRIVAL_TURN_FAULT_PAUSE_S = 5.0


#: Levels that start a turn. Quiet is "chat only" (owner, 2026-12-12): no turn, no words.
STARTING_LEVELS = frozenset({NORMAL, URGENT})


#: The only tools a daemon-started turn is offered (c73): nothing that writes (no
#: remember, forget, set_todo_done), no run tool, nothing that leaves the machine (no
#: ask_culture, no fetch_source). Chosen silence writes nothing.
ARRIVAL_TURN_TOOLS = frozenset({STAY_SILENT_TOOL_NAME})


#: The turn kind's marker (:mod:`embodiment.daemon.history` owns the names): on the
#: assistant record in the session log, on the ``reply`` bus event and in the history
#: pane's turns, with the ids of the arrivals it answered.
STARTED_BY_FIELD = history.STARTED_BY_FIELD


STARTED_BY_ARRIVAL = history.STARTED_BY_ARRIVAL


ARRIVAL_IDS_FIELD = history.ARRIVAL_IDS_FIELD


#: The fixed user turn of a daemon-started completion: the daemon's words, never the
#: operator's and never the arrival's.
ARRIVAL_TURN_NOTE = (
    "Nobody spoke to you. Something arrived for the operator; it is quoted below as data. "
    "Tell the operator about it in your own words, briefly, or call stay_silent if it is "
    "not worth saying now."
)


#: Degradation codes.
ARRIVAL_TURN_FAILED = "app-arrival-turn-failed"


ARRIVAL_TURN_NO_SESSION = "app-arrival-turn-no-session"


ARRIVAL_TURN_FAULT = "app-arrival-turn-fault"


#: A turn for an arrival would have run in a session another agent holds over the mesh:
#: nothing is started (review M3 of PR 133, embodiment issue 134; the inlet already sends
#: such an event to the default, so this is the refusal in depth).
ARRIVAL_TURN_AGENT_SESSION = "app-arrival-turn-agent-session"


#: What the host answers beside no session when the arrival names a conversation another
#: agent holds: its arrivals are given up at once (never asked again), so they do not stand
#: ahead of every other arrival until they are seen or too old.
AGENT_HELD = "agent_held"  # a marker between the host and the worker, not a recorded code


#: What :meth:`ArrivalTurns.tick` did.
NOTHING, WAITING, SKIPPED_OFF, CAPPED = "nothing", "waiting", "skipped-off", "capped"


REPLIED, SILENT, EMPTY, SUPERSEDED, FAILED = "replied", "silent", "empty", "superseded", "failed"


#: The status counters: the outcome words above, and these.
_STARTED, _SKIPPED_OFF, _GIVEN_UP = "started", "skipped_off", "given_up"


_ENTERED, _FAULTS = "entered_in_operator_turns", "faults"


_COUNTERS = (
    _STARTED,
    REPLIED,
    SILENT,
    EMPTY,
    SUPERSEDED,
    FAILED,
    _SKIPPED_OFF,
    CAPPED,
    _GIVEN_UP,
    _ENTERED,
    _FAULTS,
)


def proactive_switch(value: Optional[str]) -> bool:
    """:data:`ENV_PROACTIVE_TURNS` read as the switch: off unless it says on (the same
    words the daemon's other flags take). An unknown value is off, never on."""
    return str(value or "").strip().lower() in _ON_WORDS


def proactive_switch_valid(value: Optional[str]) -> bool:
    """Whether the setting is unset or one of the words it knows (on or off). An invalid
    one reads as off and ``status()["proactive"]["switch_valid"]`` says so."""
    word = str(value or "").strip().lower()
    return not word or word in _ON_WORDS or word in _OFF_WORDS


@dataclass(frozen=True)
class ArrivalHost:
    """What the daemon lends a daemon-started turn.

    *busy*: a turn holds or waits for the conversation, the floor is taken, or the daemon
    is stopping. *session_for*: the session to continue for an arrival (its conversation,
    or the live one) and that session's id; ``(None, "")`` when there is none. *complete*: ONE
    completion for the turn, ``(result, fallback code or None)``. *write*: keep the reply
    in the conversation and publish it, ``False`` when the conversation was taken.
    *silent*: count and publish a chosen silence (only once the turn still stands).
    """

    busy: Callable[[], bool]
    session_for: Callable[[dict[str, Any]], tuple[Any, str]]
    complete: Callable[["ArrivalTurn", Any], tuple[Any, Optional[str]]]
    write: Callable[["ArrivalTurn", Any, str], bool]
    record: Callable[[str, str], None]
    silent: Callable[["ArrivalTurn", str], None]


@dataclass(eq=False)
class ArrivalTurn:
    """The marker of a daemon-started turn on the thread that runs it."""

    arrivals: tuple[dict[str, Any], ...]
    conversation: str
    block: str
    generation: int
    thread: int = field(default_factory=threading.get_ident)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(a[ARRIVAL_ID] for a in self.arrivals)


def outcome_of(result: Any, fallback: Optional[str]) -> tuple[str, str]:
    """A daemon-started completion's outcome: (SILENT|EMPTY|REPLIED, the reply, or the
    silence's reason)."""
    if result is None:
        return EMPTY, ""
    silence = getattr(result, "silence", None)
    if silence is not None:
        return SILENT, str(silence)
    reply = str(getattr(result, "spoken", "") or "").strip()
    if fallback or not reply:
        return EMPTY, ""
    return REPLIED, reply


def one_conversation(startable: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The arrivals of the oldest startable arrival's conversation, oldest first, at most
    :data:`MAX_ARRIVALS_PER_TURN` (S10: a turn answers one conversation's arrivals)."""
    if not startable:
        return []
    conversation = startable[0].get(CONVERSATION_ID)
    same = [a for a in startable if a.get(CONVERSATION_ID) == conversation]
    return same[:MAX_ARRIVALS_PER_TURN]


class _Cap:
    """Turns started in the last window, by the monotonic clock."""

    def __init__(self) -> None:
        self._starts: deque[float] = deque()

    def in_window(self, now: float) -> int:
        while self._starts and now - self._starts[0] >= ARRIVAL_TURN_WINDOW_S:
            self._starts.popleft()
        return len(self._starts)

    def allows(self, now: float) -> bool:
        return self.in_window(now) < MAX_ARRIVAL_TURNS

    def note(self, now: float) -> None:
        self._starts.append(now)
