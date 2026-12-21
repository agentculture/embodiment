"""embodiment.daemon.app_dx_mesh_turn — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The mesh inside a turn. Split out of :mod:`embodiment.daemon.app` to keep each file under 400
lines: the methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment import mesh_tools
from embodiment.daemon.app_codes import _describe
from embodiment.daemon.app_lanes import (
    APP_MESH_FAILED,
    APP_MESH_GUARDED_WRITE,
    MESH_AGENT_FIELD,
    MESH_INBOUND_NOTE,
    MESH_PENDING_ANSWERS,
)
from embodiment.daemon.app_roles import _mesh_presence
from embodiment.daemon.app_sources import user_turn_asks
from embodiment.daemon.app_turns import _MeshInbound
from embodiment.mesh_asks import THREAD_PREFIX
from embodiment.persona_prompt import tool_prompt_language
from embodiment.personas import Persona, builtin_persona
from embodiment.tools import ToolSpec


class _MeshTurnMixin:
    """DaemonApp: the mesh inside a turn."""

    # -- the mesh inside a turn --------------------------------------------------------

    def _turn_here(self) -> Optional[Any]:
        """The typed or spoken turn THIS thread is running, if any."""
        return self._text_turn_here() or self._voice_turn_here()

    def _mesh_begin(self, turn: Any, conversation: str, inbound: Optional[_MeshInbound]) -> None:
        """Give *turn* its ask-book id, and the mesh text it reads, fenced (c14)."""
        lane = self._mesh
        if lane is None:
            return
        turn.mesh_conversation = conversation
        collector = mesh_tools.MeshCollector()
        if inbound is not None:
            turn.mesh_inbound = inbound
            turn.mesh_turn_id = inbound.turn_id  # begun as mesh-started by the caller
            turn.prompt_query = "\n".join(
                [
                    MESH_INBOUND_NOTE,
                    mesh_tools.fence_mesh_answer(inbound.nick, inbound.text, collector=collector),
                ]
            )
            turn.window = [
                (
                    {**m, "content": mesh_tools.fence_mesh_answer(inbound.nick, m["content"])}
                    if m.get("role") == "user"
                    else m
                )
                for m in turn.window
            ]
            turn.mesh = collector
        else:
            turn.mesh_turn_id = self._next_mesh_turn_id("turn")
            lane.book.begin_turn(turn.mesh_turn_id)
        with self._lock:
            answers = self._mesh_answers.pop(conversation, [])
        turn.mesh_taken = list(answers)
        if answers:
            turn.mesh_block = "\n\n".join(
                mesh_tools.fence_mesh_answer(
                    a["nick"], a["text"], ask_id=a["ask_id"], collector=collector
                )
                for a in answers
            )
            turn.mesh = collector

    def _mesh_end(self, turn: Any) -> None:
        lane = self._mesh
        if lane is not None and turn.mesh_turn_id:
            lane.book.end_turn(turn.mesh_turn_id)
        taken = getattr(turn, "mesh_taken", None)
        if taken and not getattr(turn, "mesh_consumed", False):
            # No completion answered with them (failed, superseded, refused, gated):
            # back at the front of the queue for the conversation's next turn.
            conversation = getattr(turn, "mesh_conversation", "")
            with self._lock:
                pending = self._mesh_answers.setdefault(conversation, [])
                pending[:0] = taken
                del pending[MESH_PENDING_ANSWERS:]
            turn.mesh_taken = []

    def _mesh_offered(self, turn: Any) -> bool:
        """``ask_culture`` is bound for *turn*: a lane, a turn id, a persona that allows it."""
        if self._mesh is None or turn is None or not turn.mesh_turn_id or self._seam is None:
            return False
        persona = turn.persona
        return persona is None or bool(persona.mesh_enabled)

    def _mesh_turn_specs(self) -> tuple[ToolSpec, ...]:
        """This turn's ``ask_culture`` (c50): on every turn while the lane exists.

        Switched off, the tool is still bound and refuses (``ask-refused-mesh-off``,
        recorded); nothing is sent, and no prompt line invites it.
        """
        lane = self._mesh
        turn = self._turn_here()
        if lane is None or not self._mesh_offered(turn):
            return ()
        conversation = turn.mesh_conversation
        specs = mesh_tools.build_mesh_tools(
            lane.config,
            lane.book,
            self._mesh_poster(conversation),
            turn_id=turn.mesh_turn_id,
            conversation_id=conversation,
            record=self._mesh_refused,
        )
        return tuple(self._arrival_guarded_ask(spec) for spec in specs)

    def _mesh_create_thread(self, channel: str, thread: str, text: str) -> bool:
        """One THREAD CREATE through the live client; ``False`` when it was not sent."""
        client = self._mesh_client
        if client is None or self._stopping:
            return False
        try:
            return bool(client.create_thread(channel, thread, text))
        except Exception as exc:  # noqa: BLE001  # a dead client is a failed post
            self._record(APP_MESH_FAILED, f"post: {_describe(exc)}", source="mesh")
            return False

    def _mesh_poster(self, conversation: str) -> Callable[[str, str, str], bool]:
        """``post`` for ``ask_culture``: one THREAD CREATE; a failed post closes the ask (r8)."""

        def post(channel: str, thread: str, text: str) -> bool:
            lane = self._mesh
            ask_id = thread[len(THREAD_PREFIX) :] if thread.startswith(THREAD_PREFIX) else ""
            if lane is None:
                return False
            if not self._mesh_create_thread(channel, thread, text):
                if ask_id:
                    lane.book.fail(ask_id)
                return False
            with self._lock:
                self._mesh_counts["asks_posted"] += 1
            here = self._turn_here()
            if here is not None:
                here.mesh_posts.append(channel)
                here.actions.append(f"asked Culture chat on {channel}")
            self._mesh_recent.add(channel, lane.config.nick, text, thread)
            expires = next(
                (a.get("expires_at") for a in lane.book.all() if a.get("ask_id") == ask_id), None
            )
            self._publish_mesh(
                "ask_posted",
                conversation,
                ask_id=ask_id,
                channel=channel,
                thread=thread,
                text=text,
                expires_at=expires,
            )
            return True

        return post

    def _mesh_prompt_line(self, persona: Optional[Persona]) -> str:
        """The fixed ask_culture line, in the persona's tool language, when it is offered."""
        lane = self._mesh
        turn = self._turn_here()
        if lane is None or not self._mesh_offered(turn):
            return ""
        if not lane.config.enabled or lane.config.error or self._mesh_client is None:
            return ""
        return mesh_tools.mesh_prompt_line(
            tool_prompt_language(persona if persona is not None else builtin_persona())
        )

    def _mesh_guard(self, tool: str, *spans: str) -> bool:
        """c14: True (refuse) when another agent's text is in this turn and the operator's
        own words do not ask for this write. In an agent-started turn there are none."""
        turn = self._turn_here()
        if turn is None or turn.mesh is None:
            return False
        span = next((s.strip() for s in spans if isinstance(s, str) and s.strip()), "")
        operator = "" if turn.mesh_inbound is not None else turn.query
        if not mesh_tools.mesh_write_guard(turn.mesh, tool, span, operator, user_turn_asks):
            return False
        with self._lock:
            self._mesh_counts["guarded_writes"] += 1
            guarded = self._mesh_counts["guarded_writes"]
        self._record(
            APP_MESH_GUARDED_WRITE,
            f"{tool}: another agent's text was in context and the operator did not ask "
            f"(#{guarded})",
        )
        return True

    def _mesh_user_extra(self) -> dict[str, Any]:
        """The agent's nick beside its turn in the log, for an agent-started turn."""
        inbound = getattr(self._tls, "mesh_inbound", None)
        return {MESH_AGENT_FIELD: inbound.nick} if inbound is not None else {}

    def _mesh_status(self) -> Optional[dict[str, Any]]:
        """``status.mesh`` (c45, c53): state, nick, visible servers, counters that move."""
        lane = self._mesh
        if lane is None:
            return None
        client = self._mesh_client
        state = "off"
        servers: tuple[str, ...] = ()
        presence: Optional[dict[str, Any]] = None
        sasl: Optional[str] = None
        if client is not None:
            state = str(getattr(client, "state", "") or "unknown")
            try:
                servers = tuple(client.servers())
            except Exception:  # noqa: BLE001  # a probe that fails reads as none visible
                servers = ()
            presence = _mesh_presence(client)
            sasl = getattr(client, "sasl_state", None)
        try:
            asks = lane.book.all()
        except Exception:  # noqa: BLE001  # the book never raises; belt and braces
            asks = []
        with self._lock:
            counts = dict(self._mesh_counts)
            refusals = dict(self._mesh_refusals)
            retry_pending = self._mesh_retry_at is not None
        return {
            "enabled": bool(lane.config.enabled and not lane.config.error),
            "state": state,
            "nick": lane.config.nick,
            "servers": list(servers),
            "channels": list(lane.config.channels),
            **counts,
            "asks_open": sum(1 for a in asks if a.get("status") == "open"),
            "refusals": sum(refusals.values()),
            "refusal_codes": refusals,
            "nick_retry_pending": retry_pending,
            "notices": self._mesh_notices.status(),
            "conversations": len(self.mesh_conversations()),
            "presence": presence,
            # off | pending | authenticated | unavailable | refused; never the secret
            "sasl": sasl if isinstance(sasl, str) else None,
        }
