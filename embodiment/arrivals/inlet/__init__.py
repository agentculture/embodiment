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

import threading
import time
from typing import Any, Callable, Optional

from embodiment.arrivals import store as arrivals
from embodiment.arrivals.default import SET_BY_EVENT, SET_BY_LIVE, DefaultConversation, valid_id
from embodiment.arrivals.inlet.common import (  # noqa: F401  # re-exported: the moved names
    _BY_STATUS,
    _C_ACCEPTED,
    _C_CAPPED,
    _C_DUPLICATE,
    _C_REFUSED,
    _C_RUN_KNOWN,
    _C_STALE,
    _CONVERSATION,
    _COUNTERS,
    _D_ADOPTED,
    _D_CREATED,
    _D_MOVES,
    _D_SENT,
    _EXISTS,
    _ID,
    _LEVEL,
    _LIVE,
    _OK,
    _ROW_LABEL_OK,
    _RUN_ID,
    _SOURCE,
    _TEXT,
    _TYPE,
    ACCEPTED,
    AGENT_NAMED_COUNTER,
    ARRIVAL_EVENT,
    ARRIVALS_DEFAULT_AGENT_CODE,
    ARRIVALS_DEFAULT_MISSING_CODE,
    ARRIVALS_DEFAULT_NOT_CONFIGURED_CODE,
    ARRIVALS_DEFAULT_OPEN_FAILED_CODE,
    ARRIVALS_DEFAULT_SAVE_FAILED_CODE,
    ARRIVALS_DEFAULT_UNREADABLE_CODE,
    CAP_WINDOW_S,
    CAPPED,
    DUPLICATE,
    ENV_EVENT_INLET,
    INLET_BAD_EVENT_CODE,
    INLET_CONVERSATION_FAILED_CODE,
    INLET_RESERVED_SOURCE_CODE,
    INLET_STORE_FAILED_CODE,
    INLET_UNBOUND_CODE,
    MAX_EVENTS_PER_SOURCE_PER_WINDOW,
    MAX_EVENTS_PER_WINDOW,
    OFF_WORDS,
    ON_WORDS,
    OPERATOR_ROW_TEXT,
    OUTCOMES,
    ROW_LABEL_CHARS,
    ROW_TEXT,
    RUN_KNOWN,
    STALE,
    InletHost,
    _answer,
    _clean,
    _default_answer,
    _epoch,
    _iso,
    _refusal,
    _Route,
    _Window,
    conversation_row_text,
    event_time,
    inlet_switch,
    inlet_switch_valid,
    level_of,
    new_conversation_id,
)
from embodiment.arrivals.inlet.default import (  # noqa: F401  # re-exported: the moved names
    _InletDefault,
)


class EventInlet(_InletDefault):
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
