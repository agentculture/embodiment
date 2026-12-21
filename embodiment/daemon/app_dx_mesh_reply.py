"""embodiment.daemon.app_dx_mesh_reply — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The mesh residency's replies and watch. Split out of :mod:`embodiment.daemon.app` to keep each
file under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from embodiment.bus import MESH_EVENTS
from embodiment.daemon.app_codes import CONVERSATION_PERSONAS_KEPT, _describe, _safe_name
from embodiment.daemon.app_lanes import (
    _MESH_NOTICES,
    APP_MESH_DOWN,
    APP_MESH_FAILED,
    APP_MESH_NICK_TAKEN,
    APP_MESH_REPLY_FAILED,
    MESH_CONVERSATIONS_KEPT,
    MESH_EVENT_KIND,
    MESH_VIA,
    MeshLane,
    _no_mesh_ask,
    nick_retry_wait,
)
from embodiment.daemon.app_turn_helpers import _mesh_health_of
from embodiment.daemon.app_turns import _MeshInbound
from embodiment.daemon.recall_events import UnpromptedEvent
from embodiment.mesh_asks import EXPIRED, REFUSE_RATE
from embodiment.mesh_client import MeshMessage
from embodiment.session import Session


class _MeshReplyMixin:
    """DaemonApp: the mesh residency's replies and watch."""

    def _mesh_agent_turn(self, message: MeshMessage) -> None:
        """An agent wrote to Gwen: a normal turn in that agent's conversation (q6, q9).

        Rate-capped and unable to ask (c38: ``AskBook.begin_turn(mesh_started=True)``);
        the agent's words are fenced in the prompt and the write guard is armed with no
        operator words, so remember / forget / set_todo_done always refuse here (c14).
        The reply is published to the page (the ``reply`` event) before it is sent.
        """
        lane = self._mesh
        assert lane is not None  # nosec B101 - called from the mesh worker only
        turn_id = self._next_mesh_turn_id("mesh")
        began = lane.book.begin_turn(turn_id, mesh_started=True)
        if not began.ok:
            self._mesh_refused(began.refusal or REFUSE_RATE)
            return
        try:
            found = self._mesh_conversation(message.sender)
            if found is None:
                return
            session, conversation = found
            self._publish_mesh(
                "agent_contacted",
                conversation,
                nick=message.sender,
                channel=message.channel,
                thread=message.thread or None,
                direct=message.direct,
                text=message.text,
            )
            self._mesh_notice(
                f"mesh-agent-{conversation}",
                self._mesh_notice_text("contacted", message.sender, conversation),
            )
            with self._lock:
                self._mesh_counts["agent_turns"] += 1
            self._tls.mesh_inbound = _MeshInbound(
                nick=message.sender,
                text=message.text,
                turn_id=turn_id,
                channel=message.channel,
                thread=message.thread,
                direct=message.direct,
            )
            self._tls.conversation_session = session
            self._tls.text_turn = None
            try:
                result = self._text_turns.handle_text(message.text, via=MESH_VIA)
            finally:
                self._tls.mesh_inbound = None
                self._tls.conversation_session = None
        finally:
            lane.book.end_turn(turn_id)
        if result.silent:
            return  # Gwen chose not to answer the agent (issue 90): counted, not a failure
        reply = result.reply if result.ok else ""
        if not reply:
            with self._lock:
                self._mesh_counts["reply_failures"] += 1
            self._record(
                APP_MESH_REPLY_FAILED,
                f"the agent turn gave no reply: {_safe_name(result.code or 'empty')}",
                source="mesh",
            )
            return
        sent = self._mesh_send_reply(message, reply)
        self._publish_mesh(
            "gwen_replied",
            conversation,
            nick=message.sender,
            channel=message.channel,
            thread=message.thread or None,
            direct=message.direct,
            text=reply,
            sent=sent,
        )

    def _mesh_send_reply(self, message: MeshMessage, reply: str) -> bool:
        """Back where it came from: its thread, its channel (addressed), or a DM."""
        client = self._mesh_client
        sent = False
        if client is not None and not self._stopping:
            try:
                if message.thread and message.channel:
                    sent = bool(client.reply_thread(message.channel, message.thread, reply))
                elif message.channel:
                    sent = bool(client.send(message.channel, f"{message.sender}: {reply}"))
                else:
                    sent = bool(client.send(message.sender, reply))
            except Exception as exc:  # noqa: BLE001  # a dead client is a failed send
                self._record(APP_MESH_REPLY_FAILED, _describe(exc), source="mesh")
                sent = False
        with self._lock:
            self._mesh_counts["replies_sent" if sent else "reply_failures"] += 1
        if not sent:
            self._record(
                APP_MESH_REPLY_FAILED, "the mesh client did not accept the reply", source="mesh"
            )
        return sent

    def _mesh_conversation(self, nick: str) -> Optional[tuple[Any, str]]:
        """The agent's open conversation (made on its first message): (session, id)."""
        key = nick.casefold()
        with self._lock:
            session = self._mesh_agents.get(key)
            if session is not None:
                self._mesh_agents.move_to_end(key)
                return session, str(session.session_id)
        try:
            session = Session(
                self._state,
                self._memory,
                added_by=self._config.added_by,
                ask_detector=_no_mesh_ask,
            )
        except Exception as exc:  # noqa: BLE001  # no session is a recorded skip, not a raise
            self._record(APP_MESH_FAILED, f"conversation: {_describe(exc)}", source="mesh")
            return None
        conversation = str(session.session_id)
        with self._lock:
            self._mesh_agents[key] = session
            while len(self._mesh_agents) > MESH_CONVERSATIONS_KEPT:
                self._mesh_agents.popitem(last=False)
            self._mesh_nicks[conversation] = nick
            while len(self._mesh_nicks) > CONVERSATION_PERSONAS_KEPT:
                self._mesh_nicks.popitem(last=False)
        return session, conversation

    def mesh_conversations(self) -> dict[str, str]:
        """Every agent conversation this run opened, by session id, with the agent's nick."""
        with self._lock:
            return dict(self._mesh_nicks)

    def _mesh_session(self, conversation: str) -> Optional[Any]:
        with self._lock:
            return next(
                (s for s in self._mesh_agents.values() if s.session_id == conversation), None
            )

    def _next_mesh_turn_id(self, kind: str) -> str:
        with self._lock:
            self._mesh_turn_seq += 1
            return f"{kind}-{self._mesh_turn_seq}"

    def _mesh_refused(self, code: str) -> None:
        """Every mesh refusal, counted by code and recorded (c38): ``record`` of the tool."""
        safe = _safe_name(code)
        with self._lock:
            self._mesh_refusals[safe] = self._mesh_refusals.get(safe, 0) + 1
        self._record(safe, "a mesh bound refused", source="mesh")

    def _publish_mesh(self, event: str, conversation: str, **fields: Any) -> None:
        if event not in MESH_EVENTS:  # the bus would refuse it; say which, here
            self._record(APP_MESH_FAILED, f"unknown mesh event {_safe_name(event)}")
            return
        self._publish(
            MESH_EVENT_KIND,
            {"event": event, "conversation_id": conversation, "at": time.time(), **fields},
        )

    def _voice_reply_in_flight(self) -> bool:
        """``busy`` for the mesh notices: a spoken reply is being composed or voiced."""
        return self._voice_turn is not None

    def _mesh_notice(self, key: str, text: str) -> None:
        """One spoken notice through :class:`Unprompted`: live voice on, floor free."""
        if self._voice is None or self._ear_endpoint is None or self._stopping:
            with self._lock:
                self._mesh_counts["notices_skipped_voice_off"] += 1
            return
        self._mesh_notices.offer(UnpromptedEvent(source="mesh", key=key, text=text))

    def _mesh_notice_text(self, what: str, nick: str, conversation: str) -> str:
        session = self._mesh_session(conversation)
        if session is None:
            with self._lock:
                live = self._session
                session = live if getattr(live, "session_id", None) == conversation else None
                session = session or self._resumed.get(conversation)
        _, persona = self._session_persona(session)
        language = self._session_language(session) if session is not None else None
        language = language or (persona.language if persona is not None else "he")
        return _MESH_NOTICES[what]["en" if language == "en" else "he"].format(nick=nick)

    def _mesh_tick(self) -> None:
        """Expired asks (one event each), client up/down transitions, the r7 retry."""
        lane = self._mesh
        if lane is None:
            return
        for ask in lane.book.all():
            ask_id = ask.get("ask_id")
            if ask.get("status") != EXPIRED or ask_id in self._mesh_expired:
                continue
            with self._lock:
                self._mesh_expired.add(ask_id)
                self._mesh_counts["asks_expired"] += 1
            self._publish_mesh(
                "ask_expired",
                str(ask.get("conversation_id") or ""),
                ask_id=ask_id,
                channel=ask.get("channel"),
                thread=ask.get("thread"),
            )
        self._mesh_watch_client(lane)

    def _mesh_watch_client(self, lane: MeshLane) -> None:
        client = self._mesh_client
        if client is None:
            return
        if self._mesh_retry_at is not None:
            if self._clock() >= self._mesh_retry_at:
                self._mesh_retry(client)
            return
        state = getattr(client, "state", "")
        if state == "nick-taken":
            self._mesh_nick_taken(client, lane)
            return
        health = _mesh_health_of(state)
        if health is None or health == self._mesh_health:
            return
        self._mesh_health = health
        if health == "up":
            # Registered again: a later drop may use the r7 retry again (review of #117,
            # finding 7 -- it was once per daemon lifetime). Still once per drop: a retry
            # that meets 433 again is recorded, never looped.
            self._mesh_retried = False
            self._publish("state", {"component": "mesh", "status": "online"})
            return
        records = tuple(getattr(client, "degradations", ()) or ())
        # The newest record's code, or "" when there is none (no indexing on an empty tuple).
        last = next((getattr(r, "code", "") for r in reversed(records)), "")
        self._record(APP_MESH_DOWN, _safe_name(last or state), source="mesh")

    def _mesh_nick_taken(self, client: Any, lane: MeshLane) -> None:
        """The client met 433: the one r7 retry is scheduled, or it is recorded once."""
        if self._mesh_health == "nick-taken":
            return
        counts = (client.status() or {}).get("counts", {})
        if int(counts.get("registrations", 0) or 0) > 0 and not self._mesh_retried:
            # r7: at RECONNECT her own ghost may still hold the nick. Quiet until
            # the one retry; recorded only if it persists.
            wait = lane.nick_retry_wait_s
            wait = nick_retry_wait(lane.config) if wait is None else float(wait)
            self._mesh_retry_at = self._clock() + max(0.0, wait)
            self._publish("state", {"component": "mesh", "status": "nick-retry-pending"})
            return
        self._mesh_health = "nick-taken"
        self._record(APP_MESH_NICK_TAKEN, "433 ERR_NICKNAMEINUSE", source="mesh")

    def _mesh_retry(self, client: Any) -> None:
        """The one r7 retry: close the client that met 433, build and start a new one."""
        lane = self._mesh
        assert lane is not None  # nosec B101 - called from the tick with a lane
        self._mesh_retry_at = None
        self._mesh_retried = True
        with self._lock:
            self._mesh_counts["nick_retries"] += 1
        self._safely(
            lambda: client.close(deadline=lane.config.close_deadline), APP_MESH_FAILED, "close"
        )
        self._mesh_client = None
        self._mesh_health = None
        self._mesh_connect()
