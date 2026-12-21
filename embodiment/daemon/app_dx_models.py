"""embodiment.daemon.app_dx_models — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The conversation's model: trace, probe and status. Split out of :mod:`embodiment.daemon.app` to
keep each file under 400 lines: the methods moved here unchanged and reach the rest of the app
through ``self``.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment import voice_latency as voice_latency_module
from embodiment.daemon.app_codes import (
    APP_BOOTSTRAP_DEGRADED,
    APP_SHUTDOWN_INCOMPLETE,
    _describe,
    _safe_name,
)
from embodiment.daemon.app_http import TextModelUnavailable
from embodiment.daemon.app_models import (
    APP_TEXT_MODEL_UNAVAILABLE,
    APP_VOICE_PROBE_UNMEASURED,
    APP_VOICE_ROLE_GATED,
    text_model_unavailable_text,
    voice_gate_text,
)
from embodiment.daemon.app_names import ENV_SPEAKER_ROLE
from embodiment.daemon.app_turn_helpers import _actions_trace, _target_trace
from embodiment.daemon.app_turns import _ChatTarget
from embodiment.personas import Persona
from embodiment.turn import DEGRADED_SEAM_ABORTED, TurnResult


class _ModelsMixin:
    """DaemonApp: the conversation's model: trace, probe and status."""

    def _typed_trace(self) -> dict[str, Any]:
        """The running typed turn's role/model/host, for its assistant record."""
        turn = getattr(self._tls, "text_turn", None)
        if turn is None:
            return {}
        return {
            **self._language_trace(turn.persona_id, turn.persona),
            **_target_trace(turn.target, turn.translation),
            **_actions_trace(turn),
        }

    def _language_trace(self, persona_id: str, persona: Optional[Persona]) -> dict[str, Any]:
        """``{"language": ...}`` when the turn spoke a language other than its persona's own
        (the conversation's override, t14); empty otherwise, so a record is unchanged."""
        stored = self._personas.get(persona_id)
        if persona is None or stored is None or persona.language == stored.language:
            return {}
        return {"language": persona.language}

    def _maybe_probe(self, role: str) -> None:
        """Start ONE background voice-latency probe of *role* when it is unmeasured.

        Through the real seam, under the text completion deadline (a probe call IS
        one completion; a tighter bound would censor the very latency it measures,
        lesson 1). The configured speaker is exempt. Never raises.
        """
        if role == self._config.role:
            return
        if self._voice_latency.state(role) != voice_latency_module.UNMEASURED:
            return
        with self._lock:
            if role in self._probing_roles:
                return
            self._probing_roles.add(role)
            self._probes_started += 1

        def job() -> None:
            try:
                outcome = self._voice_latency.probe(
                    role, lambda prompt: self._probe_call(role, prompt)
                )
            finally:
                with self._lock:
                    self._probing_roles.discard(role)
            if outcome.get("state") != voice_latency_module.MEASURED:
                self._record(
                    APP_VOICE_PROBE_UNMEASURED,
                    f"role {_safe_name(role)}: {outcome.get('samples', 0)} samples, "
                    f"{outcome.get('failures', 0)} failures",
                )

        try:
            self._probe_spawn(job)
        except Exception as exc:  # noqa: BLE001  # a probe that cannot start is recorded
            with self._lock:
                self._probing_roles.discard(role)
            self._record(APP_VOICE_PROBE_UNMEASURED, f"spawn: {_describe(exc)}")

    def _probe_call(self, role: str, prompt: str) -> None:
        """One probe completion of *role* through the daemon's own seam."""
        seam = self._seam if self._seam is not None else self._complete
        with self._role_holder.using(role, self._config.completion_deadline):
            seam([{"role": "user", "content": prompt}])

    def _unavailable_result(self, refusal: TextModelUnavailable, result: TurnResult) -> TurnResult:
        """The turn's answer when its chosen role refused: recorded, fixed, distinct."""
        with self._lock:
            self._models_unavailable += 1
        self._record(
            APP_TEXT_MODEL_UNAVAILABLE,
            f"role {refusal.role} answered {refusal.status} {refusal.token}; not retried",
        )
        kept = tuple(d for d in result.degradations if d.code != DEGRADED_SEAM_ABORTED)
        return TurnResult(
            spoken=text_model_unavailable_text(refusal.role),
            degradations=kept,
            tool_calls=result.tool_calls,
            steps=result.steps,
            exit_reason=APP_TEXT_MODEL_UNAVAILABLE,
            packet=result.packet,
        )

    def _voice_gated_result(self, target: _ChatTarget) -> TurnResult:
        """A spoken turn on a role not yet measured for voice: no completion, a notice."""
        gate = target.gate or voice_latency_module.UNMEASURED
        with self._lock:
            self._voice_gated += 1
        self._record(
            APP_VOICE_ROLE_GATED,
            f"role {_safe_name(target.role)} is {gate} for voice; it was not asked",
        )
        return TurnResult(
            spoken=voice_gate_text(target.role, gate), exit_reason=APP_VOICE_ROLE_GATED
        )

    def _start_capabilities(self) -> None:
        if self._capabilities is None:
            return
        try:
            self._capabilities.start()
        except Exception as exc:  # noqa: BLE001  # no role list is a degradation
            self._record(APP_BOOTSTRAP_DEGRADED, f"capabilities: {_describe(exc)}")

    def _stop_capabilities(self) -> bool:
        if self._capabilities is None:
            return True
        try:
            self._capabilities.stop()
        except Exception as exc:  # noqa: BLE001  # a stop that raises is a stop that failed
            self._record(APP_SHUTDOWN_INCOMPLETE, f"capabilities: {_describe(exc)}")
            return False
        return True

    def _models_status(self) -> dict[str, Any]:
        """``status()["models"]``: the live conversation's role and gate, the roles."""
        snapshot = self._snapshot()
        with self._lock:
            session = self._session
            probing = sorted(self._probing_roles)
            counts = (self._probes_started, self._models_unavailable, self._voice_gated)
        target = self._turn_target(session, spoken=True)
        return {
            "role": target.role,
            "model": target.model,
            "host": target.host,
            "voice_gate": target.gate,
            "speaker": {
                "setting": ENV_SPEAKER_ROLE,
                "role": self._config.role,
                "valid": self._config.role_valid,
            },
            "roles": [
                {
                    "role": getattr(r, "role", None),
                    "model": getattr(r, "model", None),
                    "ready": getattr(r, "ready", None),
                    "host": getattr(r, "host", None),
                    "voice": self._voice_latency.state(getattr(r, "role", None)),
                    "voice_p90_s": self._voice_latency.p90(getattr(r, "role", None)),
                }
                for r in (getattr(snapshot, "roles", ()) or ())
            ],
            "conversations": self._live_conversation_settings(),
            "stale": getattr(snapshot, "stale", True) if snapshot is not None else True,
            "age_s": getattr(snapshot, "age", None) if snapshot is not None else None,
            "voice_latency": self._voice_latency.snapshot(),
            "probing": probing,
            "probes_started": counts[0],
            "unavailable": counts[1],
            "voice_gated": counts[2],
        }

    def _live_conversation_settings(self) -> list[dict[str, Any]]:
        """Each live (the current and the reopened) conversation's persona, role, language."""
        with self._lock:
            live = self._session
            sessions = [(live, True), *((r, False) for r in self._resumed.values())]
        out = []
        for session, is_live in sessions:
            if session is None:
                continue
            out.append(
                {
                    "conversation": getattr(session, "session_id", None),
                    "live": is_live,
                    "persona": self._session_persona_id(session),
                    "role": self._session_role(session),
                    "language": self._session_language(session),
                }
            )
        return out
