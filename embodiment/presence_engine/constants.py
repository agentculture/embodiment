"""Constants and small helpers of the presence engine (moved from `presence_engine`)."""

from __future__ import annotations

from typing import Any

from embodiment.contract import SENSES_CHAT_KINDS

#: Default label the engine prefixes onto operator-facing lines. A host that has
#: resolved a teammate identity (see :mod:`embodiment.identity`) passes it as
#: ``speaker=``; absent one, this neutral default keeps output identical for
#: every unconfigured host — identity is configuration, never inference.
DEFAULT_SPEAKER = "presence"

#: The boundaries a driving loop hands to the pump. The first three are the
#: ordinary beats — each one offers the boundary to the muse and collects
#: whatever finished since the last. :data:`BOUNDARY_SYNTHESIS` is the
#: TERMINAL beat and behaves differently by design: it drains and never
#: considers (see :meth:`PresenceEngine.on_terminal_boundary`).
BOUNDARY_INTAKE = "intake"
BOUNDARY_OPERATOR_INPUT = "operator-input"
BOUNDARY_CADENCE_TICK = "cadence-tick"
BOUNDARY_SYNTHESIS = "synthesis"

#: The lanes of the degradation ladder. ``cortex-only`` is the DEFAULT lane, not
#: a fault state; only a *transition* into it (a muse that failed) is a
#: degradation, and that transition is always recorded.
MODE_MUSE = "muse"
MODE_CORTEX_ONLY = "cortex-only"
MODE_OFF = "off"

#: The contributing role a recorded line actually came from. A trace must never
#: let a single-model run look like two minds: a structural update is sourced to
#: ``cortex`` (it is derived from the loop's own state), and only text a muse
#: really produced is sourced to ``muse``.
SOURCE_PACKET = "packet"
SOURCE_OPERATOR = "operator"
SOURCE_MUSE = "muse"
SOURCE_CORTEX = "cortex"

#: Turn kinds. Chat-bearing turns reuse the contract's shared chat vocabulary;
#: an injection-bearing turn is a ``relay``.
TURN_ACK = "ack"
TURN_UPDATE = "update"
TURN_RELAY = "relay"

_CHAT_KIND_BY_BOUNDARY = {
    BOUNDARY_INTAKE: "talk",
    BOUNDARY_OPERATOR_INPUT: "talk",
    BOUNDARY_CADENCE_TICK: TURN_UPDATE,
    BOUNDARY_SYNTHESIS: TURN_UPDATE,
}

_CAP_NOTICE = "(update cap reached — staying quiet now; EMBODIMENT_PRESENCE_UPDATE_CAP raises it)"
_MUSE_DEGRADED_NOTICE = "(muse unavailable — continuing cortex-only)"
_RELAY_PREFIX = "→ cortex: "
_MAX_DETAIL_LEN = 200


def _chat_kind(boundary_kind: str) -> str:
    """The shared-vocabulary chat kind for a boundary (never a new schema)."""
    kind = _CHAT_KIND_BY_BOUNDARY.get(boundary_kind, "talk")
    return kind if kind in SENSES_CHAT_KINDS else "talk"


def _last_line(value: Any) -> str:
    """The last non-empty line of a state/feed value, or ``""``."""
    text = str(value or "").strip()
    if not text:
        return ""
    return text.splitlines()[-1].strip()
