"""A run's History as the page may read it (D5 t22): the core's events, projected.

The page asks the daemon for a run's history; the daemon reads one bounded window of the
run's events from the control plane and keeps only a fixed, small shape per event. Nothing
of an event's payload is passed on whole: a token, a credential, a harness's output or an
action record never leaves here. Event text is the run's own words (untrusted data): it is
clipped, never interpreted, and the page renders it as text.

Each projected event is ``{"cursor", "at", "kind", "text", "state"}``:

- ``kind`` is one of :data:`KINDS`: ``started`` (the run's first state), ``question`` (its
  text, choices' labels excluded), ``answered`` (no text: what was answered stays with the
  run), ``steered`` and ``stop-asked`` (accepted control actions; the core does not log a
  steer's message), ``finished`` (the terminal ``state``, its reason as text) and ``other``
  for every other event (output, errors, refusals, intermediate states).
- ``at`` is epoch seconds (0 when the core's time cannot be read); ``state`` is the
  terminal state of a ``finished`` event and ``None`` otherwise.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from typing import Any, Optional

#: The closed list of kinds a projected event carries.
KIND_STARTED, KIND_QUESTION, KIND_ANSWERED = "started", "question", "answered"
KIND_STEERED, KIND_STOP_ASKED, KIND_FINISHED = "steered", "stop-asked", "finished"
KIND_OTHER = "other"
KINDS = (
    KIND_STARTED,
    KIND_QUESTION,
    KIND_ANSWERED,
    KIND_STEERED,
    KIND_STOP_ASKED,
    KIND_FINISHED,
    KIND_OTHER,
)

#: The newest events a response holds, and the longest text of one, in characters.
MAX_EVENTS = 60
MAX_TEXT_CHARS = 300
#: The window read from the core: the newest events (one page; the core allows 5000).
WINDOW = 500
#: Of the events that are ``other`` (a harness's output is most of a run's log), how many of
#: the newest are kept so a busy run's question is never pushed out by its output.
OTHER_KEPT = 10
#: The core's terminal states (the contract's run states that end a run).
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out", "unanswered", "unknown"})

_KEY_KIND = "kind"


def _clip(value: object) -> str:
    return value[:MAX_TEXT_CHARS] if isinstance(value, str) else ""


def _epoch(stamp: object) -> float:
    if isinstance(stamp, str):
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _action_kind(data: dict[str, Any]) -> Optional[str]:
    action = data.get("action")
    if isinstance(action, dict) and action.get("outcome") == "accepted":
        return action.get(_KEY_KIND) if isinstance(action.get(_KEY_KIND), str) else None
    return None


def _state_event(data: dict[str, Any]) -> tuple[str, str, Optional[str]]:
    """``(kind, text, state)`` of a ``run.state`` event."""
    to = data.get("to")
    if data.get("from") is None:
        return KIND_STARTED, "", None
    if isinstance(to, str) and to in TERMINAL:
        return KIND_FINISHED, _clip(data.get("reason")), to
    return KIND_OTHER, "", None


def _question_text(data: dict[str, Any]) -> str:
    question = data.get("question")
    return _clip(question.get("text")) if isinstance(question, dict) else ""


def project_event(event: object) -> Optional[dict[str, Any]]:
    """One core event as the page may read it, or ``None`` when it is not an event."""
    if not isinstance(event, dict):
        return None
    cursor = event.get("cursor")
    if not isinstance(cursor, int) or isinstance(cursor, bool):
        return None
    raw = event.get("data")
    data = raw if isinstance(raw, dict) else {}
    kind, text, state = KIND_OTHER, "", None
    core_kind = event.get(_KEY_KIND)
    if core_kind == "run.state":
        kind, text, state = _state_event(data)
    elif core_kind == "run.question":
        kind, text = KIND_QUESTION, _question_text(data)
    elif core_kind == "run.answer":
        kind = KIND_ANSWERED
    elif core_kind == "run.control":
        kind = {"steer": KIND_STEERED, "cancel": KIND_STOP_ASKED}.get(
            _action_kind(data) or "", KIND_OTHER
        )
    return {
        "cursor": cursor,
        "at": _epoch(event.get("time")),
        "kind": kind,
        "text": text,
        "state": state,
    }


def project_events(events: object, *, read_after: int = 0) -> tuple[list[dict[str, Any]], bool]:
    """``(projected, truncated)``: oldest first, at most :data:`MAX_EVENTS`, with only the
    newest :data:`OTHER_KEPT` of the ``other`` ones. *truncated* is true when any was cut,
    or when the read started after a cursor (*read_after*, from :func:`window_start`), so
    older events exist that the window did not hold."""
    projected = [p for p in map(project_event, events if isinstance(events, list) else []) if p]
    notable = [p for p in projected if p[_KEY_KIND] != KIND_OTHER]
    others = deque((p for p in projected if p[_KEY_KIND] == KIND_OTHER), maxlen=OTHER_KEPT)
    kept = sorted(notable + list(others), key=lambda p: p["cursor"])[-MAX_EVENTS:]
    return kept, len(kept) < len(projected) or read_after > 0


def window_start(cursor: object) -> int:
    """The cursor to read after so the window holds the run's newest events."""
    return (
        max(0, cursor - WINDOW) if isinstance(cursor, int) and not isinstance(cursor, bool) else 0
    )
