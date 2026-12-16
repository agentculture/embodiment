"""The event inlet's control: a relayed event becomes one arrival (D5 t18).

Spec claims c31 and h20 (one inlet, a repeated id creates no second entry), c76 and h59
(an event older than a stated age is dropped and counted), c77 and h60 (a relayed event
about a run in Gwen's run book is dropped and counted), c40 (an event continues the
conversation it names; owner decision 2026-12-15: any other goes to the one default
conversation, see below) and c82 (every outcome is counted and every
refusal has a declared code); obligation o1's store half (culture-agents
``docs/specs/2026-12-12-d5-embodiment-integration.md``).

The route (:mod:`embodiment.http.server`) has already checked the credential and the shape
of the event. :meth:`EventInlet.accept` decides what became of it and returns what the
route needs: ``{"ok": True, "outcome": ...}`` or ``{"ok": False, "code", "http_status"}``.
The arrival is on disk (:class:`~embodiment.arrivals.store.ArrivalStore`, which saves
before it answers) before this returns. What belongs to the daemon (whether a conversation
exists, writing the first row of a new one, the bus and the wake-up of the worker that
starts a turn) is lent as an :class:`InletHost`, so this module has no daemon in it.

**The default conversation** (owner decision, 2026-12-15: "1 default conversation by default,
but side conversations allowed. Default conversation can change (Move to another one or create
a new one)"). An event that names a conversation Gwen has goes there (a side conversation) and
changes nothing else. Any other event goes to the default; when there is none yet, or it no
longer exists, that event joins the daemon's live conversation, which becomes the default
(owner decision, 2026-12-16: the default starts as the conversation the operator is in; no row
is written, the conversation is not new). With no live conversation, or one another agent
holds over the mesh, the event creates a new conversation (its first row written once, here)
and it becomes the default. Only the operator's guarded routes move the default or open a new one
(:meth:`EventInlet.move_default`, :meth:`EventInlet.new_default`); nothing in an event chooses
it. The id is kept across a restart by :class:`~embodiment.arrivals.default.DefaultConversation`.
Every read-create-set of the default is made under the inlet's one lock (lock order: the inlet,
then the store), so two events together never create two defaults.

Nothing here raises. Every number is a named constant; none comes from the spec, which
states no cap, and each says so.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Optional

from embodiment.arrivals import store as arrivals
from embodiment.arrivals.default import (
    SET_BY_EVENT,
    SET_BY_LIVE,
    SET_BY_MOVE,
    SET_BY_OPERATOR,
    DefaultConversation,
    valid_id,
)
from embodiment.session import generate_session_id

#: What an accepted request answers (the route puts it in ``outcome``): each is a 2xx. A
#: relay must not retry any of these: the event was stored, or was deliberately not.
ACCEPTED, DUPLICATE, STALE, CAPPED, RUN_KNOWN = (
    "accepted",
    "duplicate",
    "stale",
    "capped",
    "run-known",
)
OUTCOMES = (ACCEPTED, DUPLICATE, STALE, CAPPED, RUN_KNOWN)

#: The declared codes of a refusal. The first is the route's own code for a bad event (the
#: route and this module agree: a test pins it); the store cannot save is a 503 so a relay
#: that retries gets it in once the disk is back.
INLET_BAD_EVENT_CODE = "inlet-bad-event"
INLET_STORE_FAILED_CODE = "inlet-store-failed"
INLET_UNBOUND_CODE = "inlet-store-unavailable"
#: A relayed event whose source is the run reader's own (:data:`arrivals.RUN_SOURCE`, in
#: any case and with any space around it): a relay must not speak as a run Gwen started.
INLET_RESERVED_SOURCE_CODE = "inlet-reserved-source"
#: A degradation (the ledger), not a refusal: the arrival is stored and shown, but its new
#: conversation could not be opened, so a turn about it continues the live conversation.
INLET_CONVERSATION_FAILED_CODE = "inlet-conversation-failed"

#: The default conversation's codes (owner decision, 2026-12-15). Refusals of the operator's
#: routes: a move to a conversation Gwen does not have (404, nothing changes); a new
#: conversation whose first row could not be written (503, nothing changes); the state file
#: could not be saved (503 on a route, nothing changes; a degradation when an event created
#: the default, which is then held in memory); the routes are not bound (503).
ARRIVALS_DEFAULT_MISSING_CODE = "arrivals-default-missing"
ARRIVALS_DEFAULT_OPEN_FAILED_CODE = "arrivals-default-open-failed"
ARRIVALS_DEFAULT_SAVE_FAILED_CODE = "arrivals-default-save-failed"
ARRIVALS_DEFAULT_NOT_CONFIGURED_CODE = "arrivals-default-not-configured"
#: A move to a conversation another agent holds over the mesh is refused (409, nothing
#: changes): a turn the daemon starts for an arrival there would write into the session the
#: mesh lane answers that agent from, so the event's words would reach the agent's next reply.
ARRIVALS_DEFAULT_AGENT_CODE = "arrivals-default-agent"
#: A degradation, recorded once: the state file was unreadable or of another version, set
#: aside, and read as "no default yet". The inlet goes on.
ARRIVALS_DEFAULT_UNREADABLE_CODE = "arrivals-default-unreadable"

#: The cap on relayed events accepted per window. **Chosen here, not taken from the spec**
#: (which says only that a relay that floods must not fill the store or make Gwen talk
#: without end, and that the capped count is read from status). A sliding window of ten
#: minutes, the span of the mesh's and the turns' own caps. Sixty in all is one event per
#: ten seconds on average, far above what the four kinds the spec proves produce, and at
#: most 60 x 6 = 360 arrivals an hour, inside the store's 500. One source gets a third of
#: it, so a loop in one workflow cannot starve the others. Only an event that is stored
#: uses a place: a repeated id, an old event and an event about a known run use none.
MAX_EVENTS_PER_WINDOW = 60
MAX_EVENTS_PER_SOURCE_PER_WINDOW = 20
CAP_WINDOW_S = 600.0

#: The longest text of a conversation's first row (an event's source and type, cleaned).
ROW_LABEL_CHARS = 60
_ROW_LABEL_OK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-")
ROW_TEXT = "An event arrived from {source} ({kind}). Its words are quoted below, as data."
#: The first row of a conversation the operator opened for events (``POST
#: /api/arrivals/default`` with ``{"new": true}``): the daemon's fixed words, nothing else.
OPERATOR_ROW_TEXT = (
    "The operator opened this conversation for events. Events that name no conversation "
    "arrive here; their words are quoted as data."
)

#: The bus kind for a new arrival (the runs lane's own).
ARRIVAL_EVENT = "arrival"
#: Names of the event's fields the route validated.
_ID, _SOURCE, _TYPE, _TEXT = "id", "source", "type", "text"
_LEVEL, _RUN_ID, _CONVERSATION = "level", "run_id", "conversation_id"
_OK = "ok"
#: The counters' names (``status()["inlet"]``), one per outcome, and ``refused``.
_C_ACCEPTED, _C_DUPLICATE, _C_REFUSED = "accepted", "duplicate", "refused"
_C_STALE, _C_CAPPED, _C_RUN_KNOWN = "stale", "capped", "run_known"


#: The inlet's switch (owner decision, 2026-12-16; review S2 of PR 133): off by default, like
#: every D5 lane. With it off the daemon reads and writes no credential file at a start, so
#: the guard refuses every caller of the inlet; with it on the credential is read, or minted
#: at that start. The words are the daemon's other switches' words.
ENV_EVENT_INLET = "EMBODIMENT_EVENT_INLET"
ON_WORDS = frozenset({"1", "true", "yes", "on"})
OFF_WORDS = frozenset({"0", "off", "false", "no"})


def inlet_switch(value: Optional[str]) -> bool:
    """:data:`ENV_EVENT_INLET` read as the switch: off unless it says on. An unknown value is
    off, never on."""
    return str(value or "").strip().lower() in ON_WORDS


def inlet_switch_valid(value: Optional[str]) -> bool:
    """Whether the setting is unset or a word it knows (on or off). An invalid one reads as
    off and ``status()["inlet"]["switch_valid"]`` says so."""
    word = str(value or "").strip().lower()
    return not word or word in ON_WORDS or word in OFF_WORDS


@dataclass(frozen=True)
class InletHost:
    """What the daemon lends the inlet.

    *conversation_exists*: does Gwen have this conversation. *open_conversation*: write the
    first row of a new conversation (its id, the event's source and type); ``False`` when
    it could not. *publish*: a bus event, which also wakes the worker that starts a turn.
    *record*: a degradation for the ledger. *open_for_events*: write the first row of a
    conversation the operator opened for events (:data:`OPERATOR_ROW_TEXT`); without it the
    operator cannot open one (the route answers a declared refusal). *live_conversation*: the
    id of the daemon's live conversation at this moment, or ``None`` when it has none; without
    it the operator cannot move the default to the live conversation (refused as missing).
    *agent_conversation*: is this a conversation another agent holds over the mesh (never the
    default).
    """

    conversation_exists: Callable[[str], bool]
    open_conversation: Callable[[str, str, str], bool]
    publish: Callable[[str, dict[str, Any]], None]
    record: Callable[[str, str], None]
    open_for_events: Optional[Callable[[str], bool]] = None
    live_conversation: Optional[Callable[[], Optional[str]]] = None
    agent_conversation: Optional[Callable[[str], bool]] = None


def level_of(value: Any) -> str:
    """The store's level for an event's: quiet, normal or urgent as named; any other word,
    or none, is **normal**, the spec's default (owner decision, 2026-12-12)."""
    return value if isinstance(value, str) and value in arrivals.LEVELS else arrivals.NORMAL


def _epoch(value: Any) -> Optional[float]:
    """An epoch number, an epoch in a string, or an ISO 8601 string, as epoch seconds."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        return float(text) if text.replace(".", "", 1).isdigit() else _iso(text)
    except (ValueError, OverflowError, OSError):
        return None


def _iso(text: str) -> Optional[float]:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)  # a stamp with no zone is UTC
    return parsed.timestamp()


def event_time(value: Any, now: float) -> float:
    """The event's own time, for the age rule.

    An epoch number, a number in a string, or an ISO 8601 string. **An absent or
    unparseable time is *now***: an event that has just arrived and says nothing of its
    age is taken as new (the relay's rules, not Gwen, condition on time, c76). A time in
    the future is also *now*: a clock that runs ahead must not make an event immune to the
    age rule.
    """
    stamp = _epoch(value)
    if stamp is None or stamp > now:
        return now
    return stamp


def _clean(value: Any) -> str:
    text = "".join(ch if ch in _ROW_LABEL_OK else "-" for ch in str(value or ""))
    return text[:ROW_LABEL_CHARS] or "unknown"


def conversation_row_text(source: Any, kind: Any) -> str:
    """The first row of a conversation an event starts: the daemon's fixed words and the
    event's source and type, cleaned to a plain label. It holds none of the event's text
    and no operator words."""
    return ROW_TEXT.format(source=_clean(source), kind=_clean(kind))


def new_conversation_id() -> str:
    """A conversation id: the daemon's own, never derived from the event."""
    return generate_session_id()


class _Window:
    """Stores in the last window, by a monotonic clock, in total and per source."""

    def __init__(self, total: int, per_source: int, window_s: float) -> None:
        self._total, self._per_source, self._window_s = total, per_source, window_s
        self._all: Deque[float] = deque()
        self._by_source: dict[str, Deque[float]] = {}

    def _slide(self, now: float) -> None:
        while self._all and now - self._all[0] >= self._window_s:
            self._all.popleft()
        for stamps in self._by_source.values():
            while stamps and now - stamps[0] >= self._window_s:
                stamps.popleft()
        for source in [s for s, stamps in self._by_source.items() if not stamps]:
            del self._by_source[source]

    def allows(self, source: str, now: float) -> bool:
        self._slide(now)
        return len(self._all) < self._total and len(self._by_source.get(source, ())) < (
            self._per_source
        )

    def note(self, source: str, now: float) -> None:
        self._all.append(now)
        self._by_source.setdefault(source, deque()).append(now)

    def sources(self, now: float) -> int:
        self._slide(now)
        return len(self._by_source)

    def used(self, now: float) -> int:
        self._slide(now)
        return len(self._all)


#: Stored events that named a conversation another agent holds over the mesh: sent to the
#: default instead, as an event naming a conversation Gwen does not have is (review M3 of
#: PR 133, embodiment issue 134).
AGENT_NAMED_COUNTER = "agent_named_to_default"
_COUNTERS = (
    _C_ACCEPTED,
    _C_DUPLICATE,
    _C_REFUSED,
    _C_STALE,
    _C_CAPPED,
    _C_RUN_KNOWN,
    AGENT_NAMED_COUNTER,
)
#: The default's counters (``status()["inlet"]["default"]``): events sent to the default,
#: defaults created (by an event or by the operator), the operator's moves, and the times an
#: event made the live conversation the default (none existed).
_D_SENT, _D_CREATED, _D_MOVES = "sent_to_default", "defaults_created", "moves"
_D_ADOPTED = "live_adopted"
_EXISTS, _LIVE = "exists", "live"


@dataclass(frozen=True)
class _Route:
    """Where one event goes: the conversation, whether it is the default, whether new."""

    conversation: Optional[str] = None
    to_default: bool = False
    fresh: bool = False
    #: No default existed and the event joined the live conversation, which becomes it.
    adopted: bool = False
    #: The event named a conversation another agent holds: it goes to the default.
    agent_named: bool = False


_BY_STATUS = {
    arrivals.DUPLICATE: (_C_DUPLICATE, DUPLICATE),
    arrivals.DROPPED_OLD: (_C_STALE, STALE),
    arrivals.DROPPED_RUN_KNOWN: (_C_RUN_KNOWN, RUN_KNOWN),
}


def _answer(outcome: str) -> dict[str, Any]:
    return {_OK: True, "outcome": outcome}


def _refusal(code: str, status: int) -> dict[str, Any]:
    return {_OK: False, "code": code, "http_status": status}


def _default_answer(conversation: Optional[str], exists: bool, live: bool) -> dict[str, Any]:
    return {_OK: True, _CONVERSATION: conversation, _EXISTS: exists, _LIVE: live}


class EventInlet:
    """The control the route calls for a relayed event. Never raises."""

    def __init__(
        self,
        store: Optional[arrivals.ArrivalStore],
        host: InletHost,
        *,
        wall: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        total_cap: int = MAX_EVENTS_PER_WINDOW,
        source_cap: int = MAX_EVENTS_PER_SOURCE_PER_WINDOW,
        window_s: float = CAP_WINDOW_S,
        default: Optional[DefaultConversation] = None,
        enabled: bool = False,
        switch_valid: bool = True,
    ) -> None:
        self._store = store
        #: What the daemon read from :data:`ENV_EVENT_INLET`, for ``status()``. The gate is
        #: the guard: with the switch off it was given no credential and refuses every caller.
        self._switch = (enabled, switch_valid)
        #: The default conversation; in memory only when none is lent (tests, no state dir).
        self._default = default if default is not None else DefaultConversation(None)
        self._default_counts = dict.fromkeys((_D_SENT, _D_CREATED, _D_MOVES, _D_ADOPTED), 0)
        self._unreadable_recorded = False
        self._host = host
        self._wall = wall
        self._monotonic = monotonic
        self._caps = (total_cap, source_cap, window_s)
        self._window = _Window(total_cap, source_cap, window_s)
        self._lock = threading.Lock()
        self._counts = dict.fromkeys(_COUNTERS, 0)

    def accept(self, event: dict[str, Any]) -> dict[str, Any]:
        """What became of one validated event; see the module docstring."""
        if self._store is None:
            return _refusal(INLET_UNBOUND_CODE, 503)
        if str(event[_SOURCE]).strip().casefold() == arrivals.RUN_SOURCE:
            with self._lock:
                self._counts[_C_REFUSED] += 1
            return _refusal(INLET_RESERVED_SOURCE_CODE, 400)
        agent = self._agent_held(event.get("conversation"))  # outside the lock, as a move asks
        live = self._adoptable_live()  # outside the lock too: it asks the same question
        with self._lock:
            result, stored = self._decide(self._store, event, agent, live)
        if stored is not None:
            self._announce(stored)
        return result

    # -- the decision, under the lock: one id is decided once ---------------------------
    def _agent_held(self, named: Any) -> bool:
        """Does the event name a conversation another agent holds over the mesh? Asked
        before the lock is taken (it reads the daemon's own state), as
        :meth:`move_default` does."""
        asker = self._host.agent_conversation
        return asker is not None and valid_id(named) and bool(asker(named))

    def _adoptable_live(self) -> Optional[str]:
        """The live conversation's id when an event may make it the default: a well-formed
        id that no other agent holds over the mesh. Else None."""
        live = self._live_id()
        if live is None or not valid_id(live) or self._agent_held(live):
            return None
        return live

    def _decide(
        self,
        store: arrivals.ArrivalStore,
        event: dict[str, Any],
        agent: bool = False,
        live: Optional[str] = None,
    ) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
        """(the answer, the arrival when stored). *agent*: the event names a conversation
        another agent holds, so it is routed as if it named none. *live*: the live
        conversation an event may make the default, checked before the lock was taken."""
        source = str(event[_SOURCE])
        now, tick = self._wall(), self._monotonic()
        known = store.has_relayed(event[_ID])
        if not known and not self._window.allows(source, tick):
            self._counts[_C_CAPPED] += 1
            return _answer(CAPPED), None
        route = _Route() if known else self._route(event.get("conversation"), agent, live)
        added = store.add(
            event[_ID],
            level_of(event.get(_LEVEL)),
            source,
            event[_TEXT],
            event_time(event.get("time"), now),
            conversation_id=route.conversation,
            run_id=event.get(_RUN_ID),
            kind=event[_TYPE],
        )
        if added.status in _BY_STATUS:
            counter, outcome = _BY_STATUS[added.status]
            self._counts[counter] += 1
            return _answer(outcome), None
        if added.status != arrivals.STORED:
            return self._refuse(added.status), None
        self._window.note(source, tick)
        self._counts[_C_ACCEPTED] += 1
        if route.agent_named:
            self._counts[AGENT_NAMED_COUNTER] += 1
        self._settle(route, added.arrival)
        return _answer(ACCEPTED), added.arrival

    def _refuse(self, status: str) -> dict[str, Any]:
        self._counts[_C_REFUSED] += 1
        if status == arrivals.SAVE_FAILED:
            self._host.record(INLET_STORE_FAILED_CODE, "the arrival could not be saved")
            return _refusal(INLET_STORE_FAILED_CODE, 503)
        return _refusal(INLET_BAD_EVENT_CODE, 400)

    def _route(self, named: Any, agent: bool = False, live: Optional[str] = None) -> _Route:
        """The conversation the event names when Gwen has it (a side conversation, c40) and
        no other agent holds it over the mesh (*agent*: a turn there would write into the
        session that agent is answered from; review M3 of PR 133); else the default when it
        exists; else the live conversation, which becomes the default (owner decision,
        2026-12-16; *live* was checked before the lock and is adopted only while it is still
        the live one); else a new id that will become the default. A new id is only a name
        here: its first row is written once the arrival is stored."""
        if not agent and isinstance(named, str) and named and self._host.conversation_exists(named):
            return _Route(named)
        current = self._current_default()
        if current is not None and self._host.conversation_exists(current):
            return _Route(current, to_default=True, agent_named=agent)
        if live is not None and live == self._live_id():
            return _Route(live, to_default=True, adopted=True, agent_named=agent)
        return _Route(new_conversation_id(), to_default=True, fresh=True, agent_named=agent)

    def _settle(self, route: _Route, arrival: dict[str, Any]) -> None:
        """After the arrival is on disk, still under the lock: count it, and for a new
        conversation write its first row (once) and make it the default. The live
        conversation an event joined becomes the default with no row: it is not new."""
        if not route.to_default:
            return
        self._default_counts[_D_SENT] += 1
        conversation = str(route.conversation)
        if route.adopted:
            self._default_counts[_D_ADOPTED] += 1
            self._keep_default(conversation, SET_BY_LIVE)
            return
        if not route.fresh:
            return
        opened = self._host.open_conversation(
            conversation, arrival[_SOURCE], arrival.get("kind") or ""
        )
        if not opened:
            self._host.record(
                INLET_CONVERSATION_FAILED_CODE,
                "an event's new conversation could not be opened",
            )
            return
        self._default_counts[_D_CREATED] += 1
        self._keep_default(conversation, SET_BY_EVENT)

    def _keep_default(self, conversation: str, how: str) -> None:
        """Save the default an event set; when the save fails it is held in memory."""
        if not self._default.set(conversation, how):
            self._default.hold(conversation)
            self._host.record(
                ARRIVALS_DEFAULT_SAVE_FAILED_CODE,
                "the default conversation could not be saved; it is held until a restart",
            )

    def _current_default(self) -> Optional[str]:
        """The default's id; records an unreadable state file once."""
        current = self._default.get()
        if self._default.unreadable and not self._unreadable_recorded:
            self._unreadable_recorded = True
            self._host.record(
                ARRIVALS_DEFAULT_UNREADABLE_CODE,
                "the default conversation's file was set aside; there is no default yet",
            )
        return current

    # -- after the arrival is on disk ---------------------------------------------------
    def _announce(self, arrival: dict[str, Any]) -> None:
        conversation = arrival[_CONVERSATION]
        self._host.publish(
            ARRIVAL_EVENT,
            {
                "id": arrival["arrival_id"],
                _LEVEL: arrival[_LEVEL],
                _SOURCE: arrival[_SOURCE],
                _CONVERSATION: conversation,
                "seen": False,
                "at": arrival["received_at"],
                **({_RUN_ID: arrival[_RUN_ID]} if arrival.get(_RUN_ID) else {}),
            },
        )

    # -- the operator's routes (GET and POST /api/arrivals/default) ---------------------
    def _live_id(self) -> Optional[str]:
        """The daemon's live conversation's id now, or None (none, or no way to ask)."""
        asker = self._host.live_conversation
        return asker() if asker is not None else None

    def _is_live(self, conversation: Optional[str]) -> bool:
        return conversation is not None and conversation == self._live_id()

    def default_view(self) -> dict[str, Any]:
        """``{"ok", "conversation_id" (or None), "exists", "live"}``; *live* is true when the
        default is the daemon's live conversation now."""
        with self._lock:
            current = self._current_default()
            exists = current is not None and self._host.conversation_exists(current)
            live = self._is_live(current)
        return _default_answer(current, exists, live)

    def move_default(self, conversation_id: Any) -> dict[str, Any]:
        """Make a conversation Gwen has the default. One she lacks is refused (404), one
        another agent holds over the mesh too (409); nothing changes then. Arrivals already
        stored stay where they are."""
        asker = self._host.agent_conversation  # asked outside this lock: it reads the daemon's
        agent = asker is not None and valid_id(conversation_id) and asker(conversation_id)
        with self._lock:
            if not (valid_id(conversation_id) and self._host.conversation_exists(conversation_id)):
                return _refusal(ARRIVALS_DEFAULT_MISSING_CODE, 404)
            if agent:
                return _refusal(ARRIVALS_DEFAULT_AGENT_CODE, 409)
            if not self._default.set(conversation_id, SET_BY_MOVE):
                return _refusal(ARRIVALS_DEFAULT_SAVE_FAILED_CODE, 503)
            self._default_counts[_D_MOVES] += 1
            live = self._is_live(conversation_id)
        return _default_answer(conversation_id, True, live)

    def move_default_live(self) -> dict[str, Any]:
        """Make the daemon's live conversation the default, whatever its id is, read now. It
        may have no turn yet (so no log: only the daemon knows it). With none, refused (404)
        and nothing changes. It writes no first row: the live conversation is not new."""
        with self._lock:
            live = self._live_id()
            if live is None or not valid_id(live):
                return _refusal(ARRIVALS_DEFAULT_MISSING_CODE, 404)
            if not self._default.set(live, SET_BY_MOVE):
                return _refusal(ARRIVALS_DEFAULT_SAVE_FAILED_CODE, 503)
            self._default_counts[_D_MOVES] += 1
        return _default_answer(live, True, True)

    def new_default(self) -> dict[str, Any]:
        """Open a new conversation for events (its first row the operator's kind) and make
        it the default. A row or a save that fails is refused (503) and the default stays."""
        opener = self._host.open_for_events
        with self._lock:
            conversation = new_conversation_id()
            if opener is None or not opener(conversation):
                return _refusal(ARRIVALS_DEFAULT_OPEN_FAILED_CODE, 503)
            if not self._default.set(conversation, SET_BY_OPERATOR):
                return _refusal(ARRIVALS_DEFAULT_SAVE_FAILED_CODE, 503)
            self._default_counts[_D_CREATED] += 1
        return _default_answer(conversation, True, False)

    def default_controls(self) -> dict[str, Callable[..., dict[str, Any]]]:
        """The four controls the server binds to ``/api/arrivals/default``."""
        return {
            "arrivals_default_get": self.default_view,
            "arrivals_default_move": self.move_default,
            "arrivals_default_new": self.new_default,
            "arrivals_default_live": self.move_default_live,
        }

    # -- status -------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """``status()["inlet"]``: the counters (kept in memory: zero at each start), the
        cap and its use, the age after which an event is stale, and the default."""
        total, per_source, window_s = self._caps
        with self._lock:
            tick = self._monotonic()
            block = {
                "enabled": self._switch[0],
                "switch": ENV_EVENT_INLET,
                "switch_valid": self._switch[1],
                "turn_on_with": f"{ENV_EVENT_INLET}=on",
                **self._counts,
                "cap": {"total": total, "per_source": per_source, "window_s": window_s},
                "in_window": self._window.used(tick),
                "sources_tracked": self._window.sources(tick),
                "max_event_age_s": arrivals.MAX_EVENT_AGE_S,
            }
            current = self._current_default()
            counts = dict(self._default_counts)
            live = self._is_live(current)
        exists = current is not None and self._host.conversation_exists(current)
        block["default"] = {
            _CONVERSATION: current,
            _EXISTS: exists,
            _LIVE: live,
            **counts,
            "unreadable": self._default.unreadable,
            "save_failures": self._default.save_failures,
        }
        return block
