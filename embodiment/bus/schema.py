"""embodiment.bus.schema — the event envelope and the per-kind contract of
:mod:`embodiment.bus` (split out of it; ``embodiment.bus`` re-exports every name
here).

One versioned schema
---------------------
Every event this module accepts and delivers has exactly the shape
``{v, kind, ts, seq, source, data}`` (:class:`Event`), plus an optional
``gap`` field a slow subscriber's own delivery adds (see below — never sent by
a publisher). ``v`` is :data:`SCHEMA_VERSION`; ``seq`` is monotonic per
:class:`Bus` instance and assigned in the SAME critical section as in-process
delivery (round 2, defect 3 — see below), so two publishing threads can never
disagree with a subscriber about delivery order. ``kind`` is one of
:data:`EVENT_KINDS`. Every event is validated against the required-field
contract for its kind (:data:`_REQUIRED_DATA_FIELDS`, mirrored — same field
names, same kinds — in the committed JSON fixtures under
``tests/fixtures/events/``, which are this module's CONTRACT with the
dashboard web app's own tests (task ``t17``): both sides validate against the
identical files, so the two cannot drift apart silently. An event that fails
validation is never sent to the broker or to any subscriber; it is refused and
recorded as a :class:`BusDegradation` naming the kind and the failing field
(never raised — C3).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

#: Which ``data`` fields each kind REQUIRES to be present (any JSON value,
#: including ``None`` — ``zero_crossing_hz`` is legitimately absent-as-None for
#: a silent block). Mirrored field-for-field in the committed JSON fixtures
#: under ``tests/fixtures/events/`` — the contract this module and the
#: dashboard web app's tests (task t17) both validate against. Extra fields
#: beyond this set are always allowed; this module never rejects a payload for
#: carrying MORE than the contract, only for carrying less.
_REQUIRED_DATA_FIELDS: dict[str, tuple[str, ...]] = {
    "state": ("component", "status"),
    "mic": ("hot", "ear"),
    "turn": ("phase", "step_count"),
    "transcript": ("role", "text"),
    "reply": ("text",),
    "degradation": ("source", "code", "reason"),
    "features": ("direction", "env", "level_db", "noise_floor_db", "zero_crossing_hz"),
    "clients": ("count", "remote"),
    "heartbeat": (),
    "conversation": ("id", "status", "last", "turns"),
    "todo": ("id", "done", "at", "by"),
    "mesh": ("event", "conversation_id", "at"),
    "stream": ("request_id", "channel", "text"),
    "run": ("run_id", "state", "at"),
    "arrival": ("id", "level", "source", "conversation_id", "seen", "at"),
    "silence": ("reason",),
}


@dataclass(frozen=True)
class Event:
    """One envelope: ``{v, kind, ts, seq, source, data}``, plus an optional ``gap``.

    ``gap`` is never set by :meth:`Bus.publish` — it is added by
    :meth:`Subscription.get` ONLY, when THAT subscriber's own queue dropped
    one or more events since its last delivery (see the module docstring's
    slow-subscriber section). Two subscribers of the same published event can
    therefore observe the identical event with different ``gap`` values (or
    none at all) — ``gap`` describes a subscriber's delivery history, not a
    property of the occurrence itself.
    """

    v: int
    kind: str
    ts: str
    seq: int
    source: str
    data: dict[str, Any]
    gap: int = 0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "v": self.v,
            "kind": self.kind,
            "ts": self.ts,
            "seq": self.seq,
            "source": self.source,
            "data": self.data,
        }
        if self.gap:
            out["gap"] = self.gap
        return out

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


def _iter_strings(obj: Any) -> Iterable[str]:
    """Yield every string reachable inside *obj* (dict keys AND values, list/tuple
    items, recursively). Used for secret scanning — see :func:`_contains_secret`.
    """
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from _iter_strings(key)
            yield from _iter_strings(value)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _iter_strings(item)


def _contains_secret(payload: Any, secrets: Iterable[str]) -> bool:
    """True if any of *secrets* is a substring of any raw string inside *payload*.

    Round 2: scans the raw Python values, NOT a JSON-serialised string. A
    round-1 defect checked ``secret in event.to_json()`` instead — JSON
    escapes ``"`` and ``\\`` inside string values, so a secret containing
    either character (independently verified: ``ab"cd-KEY`` was NOT redacted)
    could never match the escaped text even though the unredacted secret sat
    right there in the event's own ``data`` dict. Comparing raw strings to raw
    strings has no escaping to defeat it.
    """
    secrets = [s for s in secrets if s]
    if not secrets:
        return False
    for text in _iter_strings(payload):
        for secret in secrets:
            if secret in text:
                return True
    return False


def _validate_data(kind: str, data: Any) -> Optional[str]:
    """Return the name of the first missing/invalid required field, or ``None``.

    Presence-only for most fields (any JSON value, including ``None``, counts
    as present) plus a few targeted type checks for fields whose type is part
    of the contract a consumer will branch on (``role``/``hot`` etc.) — this is
    intentionally a light, hand-rolled check, not a general JSON-Schema
    validator: the committed fixtures are the authoritative contract text for
    both this module and the dashboard's own tests, and this function only
    needs to reject what would break that contract.
    """
    if not isinstance(data, dict):
        return "data"
    required = _REQUIRED_DATA_FIELDS.get(kind, ())
    for field_name in required:
        if field_name not in data:
            return field_name
    type_check = _KIND_TYPE_CHECKS.get(kind)
    return type_check(data) if type_check is not None else None


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _plain_int(value: Any) -> bool:
    """An ``int`` that is not a ``bool`` (``True`` must not count as ``1``)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _check_transcript_types(data: dict[str, Any]) -> Optional[str]:
    if data.get("role") not in ("user", "assistant"):
        return "role"
    if not isinstance(data.get("text"), str):
        return "text"
    return None


def _check_reply_types(data: dict[str, Any]) -> Optional[str]:
    return None if isinstance(data.get("text"), str) else "text"


def _check_mic_types(data: dict[str, Any]) -> Optional[str]:
    return None if isinstance(data.get("hot"), bool) else "hot"


def _check_degradation_types(data: dict[str, Any]) -> Optional[str]:
    if not _nonempty_str(data.get("code")):
        return "code"
    if not isinstance(data.get("reason"), str):
        return "reason"
    if not _nonempty_str(data.get("source")):
        return "source"
    return None


def _check_features_types(data: dict[str, Any]) -> Optional[str]:
    return None if data.get("direction") in ("in", "out") else "direction"


def _check_clients_types(data: dict[str, Any]) -> Optional[str]:
    return None if _plain_int(data.get("count")) else "count"


#: What a ``mesh`` event says happened (t15): one of five, never free text.
MESH_EVENTS: tuple[str, ...] = (
    "ask_posted",
    "answer_arrived",
    "ask_expired",
    "agent_contacted",
    "gwen_replied",
)


def _check_mesh_types(data: dict[str, Any]) -> Optional[str]:
    if data.get("event") not in MESH_EVENTS:
        return "event"
    if not isinstance(data.get("conversation_id"), str):
        return "conversation_id"
    return None


#: What a ``run`` event says happened to a run Gwen started in the culture-agents
#: core (D5): one of six, never free text.
RUN_STATES: tuple[str, ...] = ("started", "question", "done", "failed", "cancelled", "gone")

#: How much an ``arrival`` matters (D5): one of three.
ARRIVAL_LEVELS: tuple[str, ...] = ("quiet", "normal", "urgent")


def _check_run_types(data: dict[str, Any]) -> Optional[str]:
    if not _nonempty_str(data.get("run_id")):
        return "run_id"
    return None if data.get("state") in RUN_STATES else "state"


def _check_arrival_types(data: dict[str, Any]) -> Optional[str]:
    if not _nonempty_str(data.get("id")):
        return "id"
    if data.get("level") not in ARRIVAL_LEVELS:
        return "level"
    if not isinstance(data.get("seen"), bool):
        return "seen"
    return None


#: The targeted per-kind type checks :func:`_validate_data` runs AFTER the
#: presence check, keyed by kind. Each returns the first offending field name
#: or ``None``; a kind absent here has presence-only validation.
_KIND_TYPE_CHECKS: dict[str, Callable[[dict[str, Any]], Optional[str]]] = {
    "transcript": _check_transcript_types,
    "reply": _check_reply_types,
    "mic": _check_mic_types,
    "degradation": _check_degradation_types,
    "features": _check_features_types,
    "clients": _check_clients_types,
    "mesh": _check_mesh_types,
    "run": _check_run_types,
    "arrival": _check_arrival_types,
}
