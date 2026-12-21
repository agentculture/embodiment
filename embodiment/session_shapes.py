"""The session's data shapes: turns, degradations, ask outcomes and close reports.

Moved unchanged from :mod:`embodiment.session`.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from embodiment.session_constants import (
    ACTIONS_FIELD,
    MAX_ACTION_CHARS,
    MAX_ACTIONS,
    STARTED_BY_FIELD,
)

# ── data shapes ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Turn:
    """One turn in the rolling window. Text is kept verbatim, never rewritten."""

    role: str
    text: str
    #: :data:`ACTIONS_FIELD` labels of an assistant turn; empty for most turns.
    actions: tuple[str, ...] = ()
    #: :data:`STARTED_BY_FIELD` of an assistant turn the daemon started; else ``None``.
    started_by: Optional[str] = None


def _started_by_of(value: Any) -> Optional[str]:
    """A usable :data:`STARTED_BY_FIELD` value (a short word), else ``None``."""
    return value if isinstance(value, str) and 0 < len(value) <= 32 else None


def _message(turn: Turn) -> dict[str, Any]:
    """One window message: role and content, plus the labels a turn carries."""
    message: dict[str, Any] = {"role": turn.role, "content": turn.text}
    if turn.actions:
        message[ACTIONS_FIELD] = list(turn.actions)
    if turn.started_by:
        message[STARTED_BY_FIELD] = turn.started_by
    return message


def _actions_of(value: Any) -> tuple[str, ...]:
    """The usable action labels in *value* (a list of strings), capped; else ``()``."""
    if not isinstance(value, (list, tuple)):
        return ()
    labels = [a[:MAX_ACTION_CHARS] for a in value if isinstance(a, str) and a.strip()]
    return tuple(labels[:MAX_ACTIONS])


@dataclass(frozen=True)
class SessionDegradation:
    """One host-visible, text-free degradation (constraint C3)."""

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class AskOutcome:
    """What happened when :meth:`Session.add_user` checked for an explicit ask.

    ``detected`` is ``False`` (and every other field ``False``/``None``) when
    the ask detector found nothing — the overwhelmingly common case. Never
    carries the extracted text or the record's own content; only its id.
    """

    detected: bool = False
    remembered: bool = False
    deferred: bool = False
    refused: bool = False
    record_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": self.detected,
            "remembered": self.remembered,
            "deferred": self.deferred,
            "refused": self.refused,
            "record_id": self.record_id,
        }


@dataclass(frozen=True)
class SessionCloseReport:
    """What :meth:`Session.close` left behind. Counts and codes, never text.

    ``turns_summarised`` is the size of the WINDOW ``summarise`` was actually
    shown (whenever it was invoked at all) — never the whole session's
    ``turns_seen``. The two can differ a great deal once the window has
    dropped old turns; see the module docstring's "End-of-session summary"
    section.
    """

    turns_seen: int = 0
    records_written: int = 0
    summary_landed: bool = False
    summary_deferred: bool = False
    summary_skipped: bool = False
    summary_skip_reason: Optional[str] = None
    turns_summarised: int = 0
    degradations: tuple[SessionDegradation, ...] = field(default_factory=tuple)
    degradation_counts: dict[str, int] = field(default_factory=dict)
    degradations_dropped: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "turns_seen": self.turns_seen,
            "records_written": self.records_written,
            "summary_landed": self.summary_landed,
            "summary_deferred": self.summary_deferred,
            "summary_skipped": self.summary_skipped,
            "summary_skip_reason": self.summary_skip_reason,
            "turns_summarised": self.turns_summarised,
            "degradations": [d.to_dict() for d in self.degradations],
            "degradation_counts": dict(self.degradation_counts),
            "degradations_dropped": self.degradations_dropped,
        }


TokenCounter = Callable[[list[dict[str, Any]]], int]
AskDetector = Callable[[str], Optional[str]]
Summariser = Callable[[list[dict[str, Any]]], str]


class _SummaryResultBox:
    """Where a daemon summariser thread leaves its result.

    Written once by the worker thread, read once by the calling thread after
    :attr:`done` is set (or the deadline passes) — never touched by both at
    once, so no lock is needed.
    """

    __slots__ = ("value", "error", "done")

    def __init__(self) -> None:
        self.value: Optional[str] = None
        self.error: Optional[BaseException] = None
        self.done = threading.Event()
