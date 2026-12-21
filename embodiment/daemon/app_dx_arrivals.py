"""embodiment.daemon.app_dx_arrivals — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

An arrival in the audio and in a turn. Split out of :mod:`embodiment.daemon.app` to keep each
file under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from typing import Any, Callable, Optional, cast

from embodiment import mesh_tools
from embodiment.arrivals import inlet as inlet_module
from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.daemon import arrival_voice as arrival_voice_module
from embodiment.daemon import inlet_host
from embodiment.daemon.app_codes import (
    APP_BOOTSTRAP_DEGRADED,
    APP_PERSONA_MISSING,
    APP_TURN_FAILED,
    _describe,
)
from embodiment.daemon.app_lanes import (
    APP_ARRIVAL_GUARDED_WRITE,
    ARRIVAL_GUARDED_REASON,
    ARRIVALS_SOURCE,
    FETCH_SOURCE_TOOL,
)
from embodiment.daemon.app_sources import user_turn_asks
from embodiment.daemon.app_turns import _normalised_fact
from embodiment.daemon.history import STAMP_GENERATED, VIA_EVENT, stamp, stamps
from embodiment.library import web as web_module
from embodiment.runs.book import TERMINAL_STATES as RUN_TERMINAL_STATES
from embodiment.tools import ToolSpec


class _ArrivalsMixin:
    """DaemonApp: an arrival in the audio and in a turn."""

    # -- an arrival in the audio (D5 t19; arrival_voice.py) ---------------------------

    def _live_voice_on(self) -> bool:
        """Live voice is on: an ear and a voice, and the daemon is not stopping."""
        return not (self._voice is None or self._ear_endpoint is None or self._stopping)

    def _arrival_floor_held(self) -> bool:
        """Someone holds the floor, or a spoken turn is in flight or waiting: on any
        thread (the arrival audio never runs on a voice turn's own)."""
        with self._lock:
            return bool(
                self._floor_taken
                or self._stopping
                or self._turns_in_flight > 0
                or self._turn_queue.qsize() > 0
            )

    def _arrival_speaking(self) -> bool:
        """Gwen is speaking: a spoken reply in flight, or the voice busy with any."""
        return self._voice_turn is not None or bool(getattr(self._voice, "speaking", False))

    def _arrival_play(self, pcm: bytes) -> bool:
        """The tone through the playback path the warm-up silence takes."""
        endpoint = self._ear_endpoint
        if endpoint is None:
            return False
        return self._safely(
            lambda: endpoint.play(pcm), arrival_voice_module.ARRIVAL_TONE_FAILED, "arrival tone"
        )

    def _arrival_unseen(self, arrival_id: str) -> bool:
        """The arrival under *arrival_id* is kept and not yet seen by the operator."""
        store = self._arrivals
        if store is None:
            store = getattr(self._runs, "arrivals", None)
        record = store.get(arrival_id) if store is not None else None
        if not record:
            return False
        return not record.get("seen")

    def _speak_unpublished(self, sentence: str) -> None:
        """One sentence through the voice with no ``reply`` event of the voice's own, for
        words whose caller already published them whole and marked: an arrival's words
        (:meth:`_arrival_write`) and the run-claim check's correction. The voice's bus is
        wrapped once in :class:`arrival_voice.QuietReplies`, quiet on this thread only
        while this sentence is spoken."""
        voice = self._voice
        bus = getattr(voice, "_bus", None)
        if voice is None or bus is None:
            raise RuntimeError("no voice to speak these words through")
        if not isinstance(bus, arrival_voice_module.QuietReplies):
            bus = arrival_voice_module.QuietReplies(bus)
            voice._bus = bus
        with bus.quiet():
            self._voice_speak(sentence)

    def _tick_arrivals(self) -> str:
        """One look at the arrivals waiting; at most one turn started (what it did)."""
        return self._arrival_turns.tick(self._arrival_host)

    def _arrival_turn_here(self) -> Optional[arrival_turns_module.ArrivalTurn]:
        """The daemon-started turn THIS thread runs, if any (the turn kind's marker)."""
        turn = getattr(self._tls, "arrival_turn", None)
        return turn if turn is not None and turn.thread == threading.get_ident() else None

    def _arrival_busy(self) -> bool:
        """A turn holds or waits for the conversation, the floor is taken, or the daemon
        is stopping: a daemon-started turn neither starts nor writes then."""
        with self._lock:
            return bool(
                self._stopping
                or self._floor_taken
                or self._turns_in_flight > 0
                or self._typed_in_flight > 0
                or self._voice_turn is not None
                or self._turn_queue.qsize() > 0
            )

    def _arrival_session(self, arrival: dict[str, Any]) -> tuple[Any, str]:
        """The conversation an arrival names, continued (live or reopened from its log);
        else the live one. Never a new conversation per arrival; when no live one exists
        yet, the one made for it gets a first row titled from the arrival's source (its
        cleaned label, never its text), so the history lists it (N11)."""
        conversation = arrival.get(arrival_turns_module.CONVERSATION_ID)
        if conversation and inlet_host.agent_conversation(
            self._history(), self._mesh_session, conversation
        ):
            # Never a session the mesh lane holds (review M3 of PR 133, issue 134): the turn
            # would write into the session another agent is answered from. Nothing starts.
            self._record(
                arrival_turns_module.ARRIVAL_TURN_AGENT_SESSION,
                "an arrival named a conversation another agent holds; no turn was started",
                source=ARRIVALS_SOURCE,
            )
            return None, arrival_turns_module.AGENT_HELD  # given up at once, never asked again
        if conversation:
            session = self._session_for(conversation)
            if session is not None:
                return session, conversation
        with self._lock:
            existed = self._session is not None
        session = self._ensure_session()
        if session is None:
            return None, ""
        if not existed:
            row = inlet_module.conversation_row_text(arrival.get("source"), arrival.get("kind"))
            session.transcript.write("user", row, via=VIA_EVENT)
        return session, str(getattr(session, "session_id", "") or "")

    def _arrival_still_waiting(self, arrival: dict[str, Any]) -> bool:
        """An urgent arrival still waits on the operator: its run has not ended and (for a
        question) no answer to that run was sent from here. An arrival of no known run
        waits until it is seen. Repeats stop on False."""
        run_id = arrival.get("run_id")
        lane = self._runs
        if not run_id or lane is None:
            return True
        run = lane.book.get(run_id)
        if run is not None and run.state in RUN_TERMINAL_STATES:
            return False
        control = self._run_control
        return not (
            arrival.get("kind") == "question"
            and control is not None
            and control.answered_before(run_id)
        )

    def _arrival_silent(self, turn: arrival_turns_module.ArrivalTurn, reason: str) -> None:
        """A daemon-started turn's chosen silence, counted and published only once the
        turn still stands (N12): never for a superseded or post-close completion."""
        self._publish_silence(reason, "typed")

    def _arrival_complete(
        self, turn: arrival_turns_module.ArrivalTurn, session: Any
    ) -> tuple[Any, Optional[str]]:
        """ONE completion for a daemon-started turn: the fixed note as its user turn (no
        operator words), the arrivals fenced, only read-only tools (``_turn_tools``)."""
        if self._seam is None:
            self._record(
                arrival_turns_module.ARRIVAL_TURN_FAILED,
                "the model seam was bound before the daemon saw it; no tool set can be narrowed",
                source=ARRIVALS_SOURCE,
                once=True,
            )
            return None, APP_BOOTSTRAP_DEGRADED
        _, persona = self._session_persona(session)
        if persona is None:
            return self._persona_missing_result(), APP_PERSONA_MISSING
        if not self._conversation.acquire(blocking=False):
            self._arrival_turns.operator_turn()  # a turn took it first: this one gives way
            return None, None
        try:  # the window, read while no turn writes to it
            window = [m for m in session.messages() if isinstance(m, dict)]
        finally:
            self._conversation.release()
        self._tls.arrival_turn = turn
        self._tls.turn_fallback = None
        # Run WITHOUT the conversation lock, so the operator never waits on it (the spec's
        # c32 expected him to be delayed instead). A turn that takes the conversation
        # meanwhile supersedes this one and its result is dropped; the completion itself
        # is not cancelled (the model seam has no cancel), so for a moment the gateway
        # carries two completions.
        try:
            result, _ = self._complete_turn(
                arrival_turns_module.ARRIVAL_TURN_NOTE,
                window,
                "",
                self._clock_line(),
                persona=persona,
                path="typed",
                target=self._turn_target(session, spoken=False),
            )
        finally:
            self._tls.arrival_turn = None
        return result, getattr(self._tls, "turn_fallback", None)

    def _arrival_write(
        self, turn: arrival_turns_module.ArrivalTurn, session: Any, reply: str
    ) -> bool:
        """Keep a daemon-started reply in its conversation and publish it, marked; only
        when no turn holds the conversation. ``False``: the operator came first."""
        if self._arrival_busy() or not self._conversation.acquire(blocking=False):
            return False
        try:
            if self._arrival_busy() or self._arrival_turns.superseded(turn):
                return False
            marker = {
                arrival_turns_module.STARTED_BY_FIELD: arrival_turns_module.STARTED_BY_ARRIVAL,
                arrival_turns_module.ARRIVAL_IDS_FIELD: list(turn.ids),
            }
            generated = stamps(stamp(STAMP_GENERATED, time.time()))
            session.add_assistant(reply, metadata={"timestamps": generated, **marker})
        except Exception as exc:  # noqa: BLE001  # the session is a seam; nothing is said
            self._record(
                APP_TURN_FAILED, f"arrival reply: {_describe(exc)}", source=ARRIVALS_SOURCE
            )
            return False
        finally:
            self._conversation.release()
        self._publish("reply", {"text": reply, "conversation": turn.conversation, **marker})
        self._arrival_voice.say(turn.arrivals, reply)
        return True

    def _turn_conversation(self, turn: Any) -> str:
        """The conversation *turn* belongs to (as :meth:`_runs_turn` names it)."""
        return str(
            getattr(turn, "mesh_conversation", "")
            or getattr(turn, "conversation", None)
            or getattr(self._session, "session_id", "")
            or ""
        )

    def _arrival_block(self, here: Any) -> str:
        """The fenced arrivals for THIS completion (c24, c43): a daemon-started turn's
        own; an operator turn's conversation's unread ones (and it supersedes a
        daemon-started turn in flight); nothing for a turn another agent started."""
        started = self._arrival_turn_here()
        if started is not None:
            return started.block
        if here is None or getattr(here, "mesh_inbound", None) is not None:
            return ""
        self._arrival_turns.operator_turn()
        return self._arrival_turns.take(here, self._turn_conversation(here))

    def _arrival_guard(self, tool: str, *spans: str) -> bool:
        """True (refuse) when an arrival's text is in this turn and the operator's own
        words do not ask for this write: an arrival never becomes the operator's words."""
        if self._arrival_turn_here() is not None:
            return self._refuse_in_arrival_turn(tool)  # no operator words at all (c31, h20)
        turn = self._turn_here()
        if turn is None or not self._arrival_turns.carries(turn):
            return False
        span = next((s.strip() for s in spans if isinstance(s, str) and s.strip()), "")
        if not span or user_turn_asks(turn.query, tool, span):
            return False
        self._record(
            APP_ARRIVAL_GUARDED_WRITE,
            f"{tool}: an arrival's text was in context and the operator did not ask",
        )
        return True

    def _arrival_refuses(self, tool: str, asked: Callable[[str], bool]) -> bool:
        """True (refuse) when an arrival's text is in this turn's prompt and *asked* finds
        no request in the operator's own words: an arrival never sends anything off the
        machine or drives a fetch (S9). Recorded with the tool's name only."""
        turn = self._turn_here()
        if turn is None or not self._arrival_turns.carries(turn) or asked(turn.query):
            return False
        self._record(
            APP_ARRIVAL_GUARDED_WRITE,
            f"{tool}: an arrival's text was in context and the operator did not ask",
        )
        return True

    def _arrival_guarded_ask(self, spec: ToolSpec) -> ToolSpec:
        """``ask_culture`` that posts only on the operator's own mesh request (the rule
        that routes a mesh request, :func:`mesh_tools.explicit_mesh_request`) while an
        arrival is in the turn."""
        inner = spec.fn

        def guarded(*args: Any, **kwargs: Any) -> Any:
            if self._arrival_refuses(spec.name, mesh_tools.explicit_mesh_request):
                return json.dumps({"status": "refused", "code": ARRIVAL_GUARDED_REASON})
            return inner(*args, **kwargs)

        return cast(ToolSpec, replace(spec, fn=guarded))

    def _arrival_guarded_fetch(
        self, fetch: Optional[Callable[[str], Any]]
    ) -> Optional[Callable[[str], Any]]:
        """``fetch_source``'s fetch that, while an arrival is in the turn, reads a link only
        when the operator's own words carry it (the write guard's span rule: no stem names
        a fetch, so the link itself is the span)."""
        if fetch is None:
            return None

        def guarded(url: str) -> Any:
            wanted = _normalised_fact(url).casefold()

            def asked(words: str) -> bool:
                return bool(wanted) and wanted in _normalised_fact(words).casefold()

            if self._arrival_refuses(FETCH_SOURCE_TOOL, asked):
                raise web_module.WebRefused(ARRIVAL_GUARDED_REASON)
            return fetch(url)

        return guarded

    def _refuse_in_arrival_turn(self, tool: str) -> bool:
        """A turn the daemon started has no operator words: every write is refused (True)."""
        self._record(APP_ARRIVAL_GUARDED_WRITE, f"{tool}: a turn the daemon started may not write")
        return True
