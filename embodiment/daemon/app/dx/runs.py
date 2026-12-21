"""embodiment.daemon.app.dx.runs — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The run-claim check, the runs lane and the arrival turns. Split out of
:mod:`embodiment.daemon.app` to keep each file under 400 lines: the methods moved here
unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon.app.codes import APP_BOOTSTRAP_DEGRADED, _describe
from embodiment.daemon.app.models import _fixed_reply
from embodiment.daemon.app.turns import _operator_turn, _VoiceTurn
from embodiment.daemon.history import (
    CORRECTION_FIELD,
    CORRECTION_RUN_CLAIM,
    CORRECTS_FIELD,
    STAMP_GENERATED,
    TURN_REF_FIELD,
    stamp,
    stamps,
)
from embodiment.http import server as server_module
from embodiment.persona_prompt import tool_prompt_language
from embodiment.personas import builtin_persona
from embodiment.runs import claims as run_claims_module
from embodiment.runs import lane as runs_lane_module
from embodiment.runs import tool as runs_tool_module
from embodiment.runs.config import RunsConfig
from embodiment.tools import ToolSpec


class _RunsMixin:
    """DaemonApp: the run-claim check, the runs lane and the arrival turns."""

    # -- the run-claim check (D5; runs/claims.py) ------------------------------------

    def _init_run_claims(self) -> None:
        """The check asks the runs gate's own decider (the same client and deadline); it
        writes and publishes through this daemon and speaks through the Unprompted seam."""
        gate = getattr(self._runs, "gate", None)
        self._run_claims_stop = threading.Event()
        self._run_claims = run_claims_module.ClaimCheck(
            getattr(gate, "decider", None),
            enabled=self._config.run_claim_check,
            switch_valid=self._config.run_claim_check_valid,
            lane_on=self._runs is not None,
        )
        self._run_claims.bind(
            run_claims_module.ClaimHost(
                write=self._run_claim_write,
                publish=lambda data: self._publish("reply", data),
                record=lambda code, reason: self._record(code, reason, source="runs"),
                speak=self._speak_unpublished,  # the marked event is the only reply
                live=self._live_voice_on,
                floor_held=self._arrival_floor_held,
                busy=self._arrival_speaking,
            )
        )

    def _run_claim_write(self, correction: run_claims_module.Correction) -> Optional[str]:
        """The correction as Gwen's row, marked and naming the reply it corrects, once no turn
        writes the conversation (that reply is written first); the wording written. It is
        the plain one while that reply is still Gwen's last row, else the late one, which
        says it corrects an earlier reply. ``None`` when busy past the bound, when the daemon
        is stopping (its close does not wait on this), or when the conversation is gone."""
        give_up = self._clock() + run_claims_module.WRITE_WAIT_S
        while not self._conversation.acquire(timeout=run_claims_module.POLL_S):
            if self._stopping or self._clock() > give_up:
                return None
        try:
            if self._stopping:
                return None  # read again under the lock: the close may have begun (S7)
            session = self._session_for(correction.conversation)
            if session is None:
                return None
            on_time = self._last_reply_ref(correction.conversation) == correction.corrects
            text = correction.text if on_time else correction.late_text
            generated = stamps(stamp(STAMP_GENERATED, time.time()))
            session.add_assistant(
                text,
                metadata={
                    "timestamps": generated,
                    CORRECTION_FIELD: CORRECTION_RUN_CLAIM,
                    CORRECTS_FIELD: correction.corrects,
                },
            )
            return text
        finally:
            self._conversation.release()

    def _last_reply_ref(self, conversation: str) -> Optional[str]:
        """The reference on Gwen's last row of *conversation*'s log (``None`` for a row
        without one, such as an arrival's reply or a correction)."""
        found = self._history().conversation(conversation)
        rows = [t for t in (found or {}).get("turns", []) if t["role"] == "assistant"]
        return rows[-1].get(TURN_REF_FIELD) if rows else None

    def _run_claims_after(self, turn: Any, text: str) -> None:
        """Hand a finished operator reply to the check (it decides off this thread). Only
        an operator's own turn: the run tools' rule (:meth:`_runs_turn_of`)."""
        ref = self._runs_turn_of(turn)
        if ref is None or _fixed_reply(turn):
            return
        persona = turn.persona if turn.persona is not None else builtin_persona()
        self._run_claims.after_reply(
            self._runs,
            run_claims_module.Reply(
                conversation=ref.conversation_id,
                turn_id=ref.turn_id,
                text=text,
                language="en" if tool_prompt_language(persona) == "en" else "he",
                spoken=isinstance(turn, _VoiceTurn),
                turn_ref=turn.turn_ref,
            ),
        )

    def _start_run_claims(self) -> None:
        if self._run_claims.active:
            self._run_claims.start(self._run_claims_stop)

    def _stop_run_claims(self, deadline: float) -> bool:
        return self._run_claims.stop(self._run_claims_stop, deadline)

    def _add_secret(self, value: str) -> None:
        """A secret learned while running (a run token, D5 c75) joins every scrub set:
        the reply scrub here, the bus's redaction and the dashboard stream's."""
        if not isinstance(value, str) or not value:
            return
        forms = server_module.redaction_forms((value,))
        with self._lock:
            self._secret_forms = tuple(dict.fromkeys((*self._secret_forms, *forms)))
        for target, name in ((self._bus, "add_redact"), (self._server, "add_redaction")):
            add = getattr(target, name, None)
            if callable(add):
                add(value)

    def _runs_turn(self) -> Optional[runs_tool_module.TurnRef]:
        """The operator turn THIS thread runs, for the run tools; ``None`` for any other.

        Allowed only: a spoken turn, a typed turn from the chat page and a clip recorded on
        the page's mic. Refused by default: a turn another agent started on the mesh, an
        uploaded file (its words are not necessarily his), and any turn of another kind,
        such as one the daemon starts."""
        return self._runs_turn_of(self._turn_here())

    def _runs_turn_of(self, turn: Any) -> Optional[runs_tool_module.TurnRef]:
        """*turn* as the run tools name it, when it is an operator turn; else ``None``."""
        if not _operator_turn(turn):
            return None
        conversation = (
            turn.mesh_conversation
            or getattr(turn, "conversation", None)
            or str(getattr(self._session, "session_id", "") or "")
        )
        if not conversation:
            return None
        path = "voice" if isinstance(turn, _VoiceTurn) else "typed"
        return runs_tool_module.TurnRef(conversation, f"{path}-{turn.serial}", turn.query)

    def _runs_turn_specs(self) -> tuple[ToolSpec, ...]:
        """``start_run`` and ``stop_run`` (D5 t15): only with the lane configured, and
        only on a spoken or typed turn of the operator's own, never a mesh-started one."""
        lane = self._runs
        if lane is None or self._runs_turn() is None:
            return ()
        return runs_tool_module.build_run_tools(lane, self._runs_turn, self._run_words)

    def _start_runs(self) -> None:
        lane = self._runs
        if lane is None:
            return
        try:
            lane.start()
        except Exception as exc:  # noqa: BLE001  # no lane thread is a degradation, not a crash
            self._record(APP_BOOTSTRAP_DEGRADED, f"runs: {_describe(exc)}", source="runs")

    def _stop_runs(self, deadline: float) -> bool:
        lane = self._runs
        return True if lane is None else bool(lane.stop(deadline))

    def _runs_status(self) -> dict[str, Any]:
        """``status()["runs"]``: the lane on or off, counts by state, the last error code;
        never a token."""
        lane = self._runs
        if lane is None:
            return runs_lane_module.off_status(self._runs_config or RunsConfig())
        return lane.status()

    def _arrivals_status(self) -> dict[str, Any]:
        """``status()["arrivals"]``: the store's kept, unseen and drop counts, or why none."""
        store = (
            self._arrivals if self._arrivals is not None else getattr(self._runs, "arrivals", None)
        )
        return {"enabled": False} if store is None else {"enabled": True, **store.status()}

    # -- a turn the daemon starts for an arrival (D5 t17; arrival_turns.py) -----------

    def _push_off_status(self, has_store: bool) -> dict[str, Any]:
        """``status()["push"]`` while push is off: why, and which setting is missing."""
        config = self._config
        reason = push_relay_module.off_reason(
            config.web_push, config.web_push_valid, config.public_hostname, has_store
        )
        return push_relay_module.off_status(
            reason or push_relay_module.OFF_NOT_OPENED,
            switch_valid=config.web_push_valid,
            missing=push_relay_module.missing_settings(config.web_push, config.public_hostname),
        )

    def _publish_and_kick(self, kind: str, data: dict[str, Any]) -> None:
        """The runs lane's publish: a new ``arrival`` also wakes the arrival worker."""
        self._publish(kind, data)
        if kind == runs_lane_module.ARRIVAL_EVENT:
            self._arrival_voice.arrived(data)
            self._arrival_turns.kick()
        if self._push is not None:
            self._push.on_publish(kind, data)  # queues only: the send is on its own thread

    def _start_arrival_turns(self) -> None:
        if self._arrival_turns.has_store:
            self._arrival_turns.start(self._arrival_host, self._arrival_stop)
            self._arrival_voice.start(self._arrival_stop)

    def _stop_arrival_turns(self, deadline: float) -> bool:
        turns = self._arrival_turns.stop(self._arrival_stop, deadline)
        voice = self._arrival_voice.stop(self._arrival_stop, deadline)
        pushed = self._push.stop(deadline) if self._push is not None else True
        return voice & turns & pushed
