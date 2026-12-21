"""embodiment.daemon.recall_events.types — the constants, records and helpers of recall events.

Moved out of ``embodiment.daemon.recall_events`` unchanged; ``recall_events`` re-exports every name.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

LANDED_BEFORE_FIRST_SENTENCE = "before_first_sentence"


LANDED_DURING_REPLY = "during_reply"


LANDED_FOLLOW_UP = "follow_up"


LANDED_DROPPED = "dropped"


_LANDINGS = (
    LANDED_BEFORE_FIRST_SENTENCE,
    LANDED_DURING_REPLY,
    LANDED_FOLLOW_UP,
    LANDED_DROPPED,
)


#: The reply. ``memory`` is set when the memory landed inside the head start
#: (the first and only completion) or before the first sentence was spoken (a
#: regeneration); otherwise it is empty.
PURPOSE_REPLY = "reply"


#: The not-yet-spoken remainder, given the memory and what was already said.
PURPOSE_REMAINDER = "remainder"


#: The memory contradicts what was said; speak a correction from here.
PURPOSE_RESTART = "restart"


#: The one memory follow-up for a reply that has already finished.
PURPOSE_FOLLOW_UP = "follow-up"


DROP_ALREADY_SPOKEN = "already-spoken"


DROP_BELOW_THRESHOLD = "below-threshold"


DROP_BUSY = "busy"


DROP_CLOSED = "closed"


DROP_COMPOSE_FAILED = "compose-failed"


DROP_EMPTY = "empty"


DROP_FLOOR_HELD = "floor-held"


DROP_MALFORMED = "malformed"


DROP_NO_THRESHOLD = "no-threshold"


DROP_NO_WINDOW = "no-window"


DROP_OUTSIDE_WINDOW = "outside-window"


DROP_RECALL_FAILED = "recall-failed"


DROP_SPEAK_FAILED = "speak-failed"


DROP_SUPERSEDED = "superseded"


DROP_UNSPEAKABLE = "unspeakable"


#: The reply was a chosen silence (issue 90): a late memory must not break it.
DROP_CHOSE_SILENCE = "chose-silence"


RECALL_EVENTS_RECALL_FAILED = "recall-events-recall-failed"


RECALL_EVENTS_COMPLETE_FAILED = "recall-events-complete-failed"


RECALL_EVENTS_SPEAK_FAILED = "recall-events-speak-failed"


RECALL_EVENTS_SEAM_FAILED = "recall-events-seam-failed"


#: Not a fault: the spec asks that every restart record why it restarted.
RECALL_EVENTS_RESTARTED = "recall-events-restarted"


RECALL_EVENTS_CLOSED = "recall-events-closed"


#: Size of the arrival-sample ring in :meth:`BackgroundRecall.status`. A
#: memory bound for a long-running daemon, not a measurement window.
DEFAULT_MAX_SAMPLES = 256


#: Seconds a turn waits for recall before its first completion. Mirrors
#: :data:`embodiment.memory.DEFAULT_DEADLINE` (pinned equal by a test, not
#: imported, to keep this module's import footprint to safe_reason/turn/voice):
#: the old synchronous path's bound on how long a spoken turn waits for memory.
DEFAULT_HEAD_START_S = 0.25


#: Bound on the dedup keys :class:`Unprompted` remembers.
_MAX_KEYS = 1024


def _no_record(code: str, reason: str) -> None:
    """The record sink when none is injected: counting still happens in status()."""


@dataclass(frozen=True)
class Recalled:
    """What the recall seam returns.

    *rendered* is prompt text from :func:`embodiment.memory.render_recalled`
    (already quoted and attributed — the ONE place recall enters a prompt);
    empty means nothing to use. *relevance* is the best record's similarity in
    the units of :attr:`RecallEventsConfig.follow_up_threshold`, or ``None``
    when the recall mode scores nothing. *count* is how many records rendered.
    """

    rendered: str = ""
    relevance: Optional[float] = None
    count: int = 0


@dataclass(frozen=True)
class CompletionRequest:
    """One call to the injected ``complete`` seam. It returns the text to speak.

    *query* is the user's words verbatim; *memory* the rendered recall (empty
    unless it landed in time); *spoken* the sentences already handed to the
    voice, in order — the context a remainder, restart or follow-up builds on.
    """

    purpose: str
    query: str
    memory: str = ""
    spoken: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecallEventsConfig:
    """Knobs. Both follow-up gates default to OFF; see the module docstring.

    *follow_up_window_s* is seconds from the reply's end to the arrival, to be
    derived from the measured arrival distribution (plan ``t18``), never
    guessed. *follow_up_threshold* is the calibrated ``c52`` threshold; an
    arrival clears it at ``relevance >= threshold``. *head_start_s* is how long
    a turn waits for recall before its first completion (see the module
    docstring); ``0``, ``None`` or anything not a positive finite number turns
    it off.
    """

    follow_up_window_s: Optional[float] = None
    follow_up_threshold: Optional[float] = None
    max_samples: int = DEFAULT_MAX_SAMPLES
    head_start_s: Optional[float] = DEFAULT_HEAD_START_S


@dataclass(frozen=True)
class ReplyOutcome:
    """What :meth:`BackgroundRecall.run_turn` did with the reply."""

    turn_id: int
    spoken: tuple[str, ...] = ()
    regenerated: bool = False
    restarted: bool = False
    interrupted: bool = False
    sentences_dropped: int = 0
    #: The first completion chose silence (``stay_silent``): nothing was said, and no
    #: fallback stood in for it.
    silent: bool = False


@dataclass(frozen=True)
class UnpromptedEvent:
    """A request for Gwen to speak with nobody having spoken to her.

    *source* is a short label (``recall``, ``job``…) restricted before it is
    counted. *key* deduplicates: at most one utterance per key. *not_after* is
    an absolute time on the seam's clock past which the event is stale.
    *still_relevant*, when given, is asked before composing. Exactly one of
    *text* (ready words) or *compose* (a callable producing them, e.g. a
    completion) supplies what to say; *compose* wins when both are given.
    """

    source: str
    key: str
    text: str = ""
    compose: Optional[Callable[[], str]] = None
    not_after: Optional[float] = None
    still_relevant: Optional[Callable[[], bool]] = None


@dataclass(frozen=True)
class UnpromptedOutcome:
    """What :meth:`Unprompted.offer` did. *reason* is empty when it spoke whole."""

    spoken: bool
    reason: str = ""
    sentences_spoken: int = 0


@dataclass
class _Arrival:
    recalled: Recalled
    failed: bool
    at: Optional[float]


@dataclass
class _Turn:
    turn_id: int
    query: str
    started_at: Optional[float]
    replying: bool = True
    reply_done_at: Optional[float] = None
    pending: Optional[_Arrival] = None
    classified: bool = False
    spoken: list[str] = field(default_factory=list)
    #: Set by the recall job once its arrival is stored or handed on (or failed).
    landed: threading.Event = field(default_factory=threading.Event)
    #: The reply was a chosen silence; a late arrival is dropped, never followed up.
    silent: bool = False


def _coerce_recalled(value: object) -> Recalled:
    """Accept a :class:`Recalled`, a bare rendered string, or anything (= empty)."""
    if isinstance(value, Recalled):
        rendered = value.rendered if isinstance(value.rendered, str) else ""
        relevance = value.relevance
        if (
            isinstance(relevance, bool)
            or not isinstance(relevance, (int, float))
            or not math.isfinite(float(relevance))
        ):
            relevance = None
        count = value.count if isinstance(value.count, int) else 0
        return Recalled(
            rendered=rendered,
            relevance=None if relevance is None else float(relevance),
            count=count,
        )
    if isinstance(value, str):
        return Recalled(rendered=value)
    return Recalled()


def _finite(value: Optional[float]) -> Optional[float]:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _start_thread(job: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=job, name="embodiment-recall-event", daemon=True)
    thread.start()
    return thread
