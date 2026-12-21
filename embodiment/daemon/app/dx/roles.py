"""embodiment.daemon.app.dx.roles — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The conversation's model and its route. Split out of :mod:`embodiment.daemon.app` to keep each
file under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from embodiment import mesh_tools
from embodiment import voice_latency as voice_latency_module
from embodiment.daemon.app.codes import APP_BOOTSTRAP_DEGRADED, _describe
from embodiment.daemon.app.lanes import (
    APP_ACTION_RECORD_FORGED,
    APP_MESH_CLAIM_UNBACKED,
    APP_MESH_ROUTE_UNAVAILABLE,
    MESH_ROUTE_ROLES,
)
from embodiment.daemon.app.models import CONVERSATION_ROLES_KEPT
from embodiment.daemon.app.turn_helpers import _note_actions
from embodiment.daemon.app.turns import _ChatTarget


class _RolesMixin:
    """DaemonApp: the conversation's model and its route."""

    # ── the conversation's model (t12): one holder, the trace, the voice gate ──

    @property
    def voice_latency(self) -> voice_latency_module.VoiceLatency:
        """Per-role voice latency (``<state>/voice-latency.json``, 0600)."""
        return self._voice_latency

    def conversation_role(self, conversation: Optional[str] = None) -> str:
        """The chat role *conversation* (``None``: the live one) asks.

        The role chosen for it, else (on continue) the one its log names, else its
        persona's ``default_role`` — the configured speaker for the built-in.
        """
        if conversation is None:
            with self._lock:
                session = self._session
        else:
            session = self._session_for(conversation)
        return self._session_role(session)

    def set_conversation_role(self, role: Any, conversation: Optional[str] = None) -> Optional[str]:
        """Make *conversation* (``None``: the live one) ask *role*; the role, or ``None``.

        Refused (``None``, nothing changes) unless the latest capabilities snapshot
        lists *role* as a chat role — the configured speaker is always accepted, so
        going back to it never depends on a poll — or when there is no such
        conversation. A running turn keeps its role; the next one takes this. A role
        whose voice latency is unmeasured starts ONE background probe.
        """
        if voice_latency_module.combo_key(role) != role:
            return None
        if role != self._config.role and self._listed(role) is None:
            return None
        session = (
            self._ensure_session() if conversation is None else self._session_for(conversation)
        )
        if session is None:
            return None
        key = self._persona_key(conversation, session)
        with self._lock:
            self._keep_role(key, role)
        self._maybe_probe(role)
        return role

    def _keep_role(self, key: str, role: str) -> None:
        """Record *key*'s role, bounded. Caller holds ``self._lock``."""
        self._conversation_roles[key] = role
        self._conversation_roles.move_to_end(key)
        while len(self._conversation_roles) > CONVERSATION_ROLES_KEPT:
            self._conversation_roles.popitem(last=False)

    def _session_role(self, session: Any) -> str:
        chosen = self._chosen_role(session)
        if chosen is not None:
            return chosen
        persona = self._personas.get(self._session_persona_id(session))
        if persona is None or persona.builtin:
            return self._config.role
        return persona.default_role

    def _snapshot(self) -> Any:
        """The latest capabilities snapshot, or ``None`` (no poller, or it failed)."""
        if self._capabilities is None:
            return None
        try:
            return self._capabilities.snapshot()
        except Exception as exc:  # noqa: BLE001  # an injected poller is not trusted
            self._record(APP_BOOTSTRAP_DEGRADED, f"capabilities: {_describe(exc)}", once=True)
            return None

    def _listed(self, role: str) -> Optional[Any]:
        """The snapshot's entry for *role*, or ``None`` when it does not list it."""
        snapshot = self._snapshot()
        for entry in getattr(snapshot, "roles", ()) or ():
            if getattr(entry, "role", None) == role:
                return entry
        return None

    def _default_target(self) -> _ChatTarget:
        role, deadline = self._config.role, self._config.completion_deadline
        entry = self._listed(role)
        return _ChatTarget(
            role=role,
            deadline=deadline,
            model=getattr(entry, "model", None) or None,
            host=getattr(entry, "host", None) or None,
        )

    def _turn_target(self, session: Any, *, spoken: bool, query: str = "") -> _ChatTarget:
        """The role ONE turn asks and its bound, snapshotted when the turn begins.

        The configured speaker (senses, unless :data:`ENV_SPEAKER_ROLE` names another)
        keeps the text completion deadline on every path, byte for byte. Any other role
        answers a typed turn under that same bound (the same quantity: one text
        completion), and a SPOKEN turn only when its voice latency is measured, under
        the deadline derived from that measurement; otherwise the turn is gated
        (``gate`` names the state).
        """
        role = self._session_role(session)
        routed = self._mesh_route(session, role, query, spoken)
        if routed is not None:
            role = routed
        entry = self._listed(role)
        deadline = self._config.completion_deadline
        gate: Optional[str] = None
        if spoken and role != self._config.role:
            with self._lock:
                probing = role in self._probing_roles
            state = voice_latency_module.PROBING if probing else self._voice_latency.state(role)
            derived = self._voice_latency.spoken_deadline(role)
            if state == voice_latency_module.MEASURED and derived is not None:
                deadline = derived
            else:
                gate = (
                    state
                    if state != voice_latency_module.MEASURED
                    else voice_latency_module.UNMEASURED
                )
        return _ChatTarget(
            role=role,
            deadline=deadline,
            model=getattr(entry, "model", None) or None,
            host=getattr(entry, "host", None) or None,
            gate=gate,
            routed="mesh-request" if routed is not None else None,
        )

    def _mesh_route(self, session: Any, role: str, query: str, spoken: bool) -> Optional[str]:
        """The role an explicit mesh request runs on instead of the default speaker, or
        ``None`` (operator, 2026-11-01: senses claimed an ask it never made).

        Only when the operator's words ask for a mesh question, the conversation is on the
        configured speaker by default (no role chosen for it, by the operator or a persona),
        and the persona may ask. Cortex, else worker, whichever is ready; a spoken turn
        only takes one whose voice latency is measured (a gated role would be silent). A
        speaker that is itself a mesh role (``EMBODIMENT_SPEAKER_ROLE=worker``) ends the
        search when reached: the turn stays where it is, nothing counted or recorded."""
        lane = self._mesh
        if lane is None or not lane.config.enabled or not query or role != self._config.role:
            return None
        if self._chosen_role(session) is not None:
            return None
        _, persona = self._session_persona(session)
        if persona is not None and not persona.mesh_enabled:
            return None
        if not mesh_tools.explicit_mesh_request(query):
            return None
        for candidate in MESH_ROUTE_ROLES:
            if candidate == role:
                return None
            entry = self._listed(candidate)
            if entry is None or not getattr(entry, "ready", False):
                continue
            if spoken and self._voice_latency.state(candidate) != voice_latency_module.MEASURED:
                continue
            with self._lock:
                self._mesh_counts["routed_turns"] += 1
            return candidate
        self._record(
            APP_MESH_ROUTE_UNAVAILABLE,
            "an explicit mesh request stayed on the default speaker: no routed role ready",
            source="mesh",
            once=True,
        )
        return None

    def _operator_words(self, message: str) -> str:
        """*message* when the operator wrote it; ``""`` on a turn an agent started (an
        agent's words never route a turn, only the operator's explicit request)."""
        return "" if getattr(self._tls, "mesh_inbound", None) else message

    def _chosen_role(self, session: Any) -> Optional[str]:
        """The role CHOSEN for *session* (by the operator), or ``None``."""
        key = self._persona_key(None, session) if session is not None else None
        with self._lock:
            return self._conversation_roles.get(key) if key is not None else None

    def _reply_checks(
        self, turn: Any, spoken: str, english: bool, tool_calls: Iterable[str]
    ) -> str:
        """The checks no model is trusted with (2026-11-01): forged ``[done: ...]`` lines go,
        the turn's real actions are noted, and a claimed ask with no post is corrected."""
        spoken, forged = mesh_tools.strip_action_records(spoken)
        if forged:
            self._record(
                APP_ACTION_RECORD_FORGED,
                f"{forged} [done: ...] line(s) in a reply were removed",
                source="mesh",
            )
        if turn is None:
            return spoken
        _note_actions(turn, tool_calls)
        return self._mesh_claim_check(turn, spoken, english)

    def _mesh_claim_check(self, turn: Any, spoken: str, english: bool) -> str:
        """*spoken*, with a fixed correction when it claims a mesh ask this turn never
        posted (2026-11-01 live run). Never trusts the model: a pattern, not a judge."""
        if self._mesh is None or turn.mesh_posts or not mesh_tools.claims_mesh_ask(spoken):
            return spoken
        with self._lock:
            self._mesh_counts["claims_unbacked"] += 1
        self._record(
            APP_MESH_CLAIM_UNBACKED,
            "a reply claimed a mesh ask and none was posted; a correction was added",
            source="mesh",
        )
        turn.actions.append("claimed an ask on Culture chat; nothing was sent")
        correction = mesh_tools.CLAIM_CORRECTION_EN if english else mesh_tools.CLAIM_CORRECTION_HE
        return f"{spoken}\n\n{correction}"
