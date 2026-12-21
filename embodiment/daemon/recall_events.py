"""embodiment.daemon.recall_events — recall off the voice turn's critical path.

Plan task ``t13`` of ``gwen-remembers-recordings`` (operator decision ``q8``):
*the turn starts generating without waiting for memory, and recall results
arrive as an event — used by the reply's next sentence, or starting Gwen
speaking, or stopping and restarting her.* This module is that orchestration
and nothing else. It owns no socket, no audio, no model and no prompt; every
one of those arrives injected, so the whole of it is testable without a
daemon. Wiring it into :mod:`embodiment.daemon.app` is task ``t16``.

What the generation seam can and cannot do
-------------------------------------------
Generation is ONE non-streaming completion (``app.py:http_complete``) and
:mod:`embodiment.voice` splits the finished reply into sentences. A completion
already in flight therefore cannot absorb a memory that lands while it runs,
and neither can the sentences it already produced. So "the next sentence
uses it" is built the only way the seam allows: at each sentence boundary the
reply loop looks for an arrival, and on one it asks for a **second**
completion for the not-yet-spoken remainder, given the memory and the
sentences already spoken as context. The first completion's unspoken
sentences are **dropped, never spliced** (``c59``) — and counted
(``sentences_dropped``), because the cost of a second completion is real and
unmeasured (plan risk on ``t13``).

Degrade, never raise
--------------------
No public method raises. A raising ``floor_held`` counts as *held* (never talk
over someone because a seam broke); a raising clock makes a late arrival fall
outside every window; a raising ``spawn`` drops that turn's recall and the
turn still replies; a raising ``speak`` ends that utterance. Each is recorded.

Moved with their code into sibling modules (``recall_events`` re-exports every name, so the
import paths are unchanged): ``recall_events_types``, ``recall_events_unprompted``,
``recall_events_background`` and the mixins ``recall_events_turn`` and ``recall_events_late``.
"""

from __future__ import annotations

# isort: off
from embodiment.daemon.recall_events_types import CompletionRequest  # noqa: F401
from embodiment.daemon.recall_events_types import DEFAULT_HEAD_START_S  # noqa: F401
from embodiment.daemon.recall_events_types import DEFAULT_MAX_SAMPLES  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_ALREADY_SPOKEN  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_BELOW_THRESHOLD, DROP_BUSY  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_CHOSE_SILENCE, DROP_CLOSED  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_COMPOSE_FAILED, DROP_EMPTY  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_FLOOR_HELD, DROP_MALFORMED  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_NO_THRESHOLD, DROP_NO_WINDOW  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_OUTSIDE_WINDOW  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_RECALL_FAILED  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_SPEAK_FAILED, DROP_SUPERSEDED  # noqa: F401
from embodiment.daemon.recall_events_types import DROP_UNSPEAKABLE  # noqa: F401
from embodiment.daemon.recall_events_types import LANDED_BEFORE_FIRST_SENTENCE  # noqa: F401
from embodiment.daemon.recall_events_types import LANDED_DROPPED, LANDED_DURING_REPLY  # noqa: F401
from embodiment.daemon.recall_events_types import LANDED_FOLLOW_UP, PURPOSE_FOLLOW_UP  # noqa: F401
from embodiment.daemon.recall_events_types import PURPOSE_REMAINDER, PURPOSE_REPLY  # noqa: F401
from embodiment.daemon.recall_events_types import PURPOSE_RESTART  # noqa: F401
from embodiment.daemon.recall_events_types import RECALL_EVENTS_CLOSED  # noqa: F401
from embodiment.daemon.recall_events_types import RECALL_EVENTS_COMPLETE_FAILED  # noqa: F401
from embodiment.daemon.recall_events_types import RECALL_EVENTS_RECALL_FAILED  # noqa: F401
from embodiment.daemon.recall_events_types import RECALL_EVENTS_RESTARTED  # noqa: F401
from embodiment.daemon.recall_events_types import RECALL_EVENTS_SEAM_FAILED  # noqa: F401
from embodiment.daemon.recall_events_types import RECALL_EVENTS_SPEAK_FAILED  # noqa: F401
from embodiment.daemon.recall_events_types import RecallEventsConfig, Recalled  # noqa: F401
from embodiment.daemon.recall_events_types import ReplyOutcome, UnpromptedEvent  # noqa: F401
from embodiment.daemon.recall_events_types import UnpromptedOutcome, _Arrival  # noqa: F401
from embodiment.daemon.recall_events_types import _LANDINGS, _MAX_KEYS, _Turn  # noqa: F401
from embodiment.daemon.recall_events_types import _coerce_recalled, _finite  # noqa: F401
from embodiment.daemon.recall_events_types import _no_record, _start_thread  # noqa: F401
from embodiment.daemon.recall_events_unprompted import Unprompted  # noqa: F401
from embodiment.daemon.recall_events_background import BackgroundRecall  # noqa: F401

# isort: on

__all__ = [
    "LANDED_BEFORE_FIRST_SENTENCE",
    "LANDED_DURING_REPLY",
    "LANDED_FOLLOW_UP",
    "LANDED_DROPPED",
    "PURPOSE_REPLY",
    "PURPOSE_REMAINDER",
    "PURPOSE_RESTART",
    "PURPOSE_FOLLOW_UP",
    "DROP_ALREADY_SPOKEN",
    "DROP_BELOW_THRESHOLD",
    "DROP_BUSY",
    "DROP_CLOSED",
    "DROP_COMPOSE_FAILED",
    "DROP_EMPTY",
    "DROP_FLOOR_HELD",
    "DROP_MALFORMED",
    "DROP_NO_THRESHOLD",
    "DROP_NO_WINDOW",
    "DROP_OUTSIDE_WINDOW",
    "DROP_RECALL_FAILED",
    "DROP_SPEAK_FAILED",
    "DROP_SUPERSEDED",
    "DROP_UNSPEAKABLE",
    "RECALL_EVENTS_RECALL_FAILED",
    "RECALL_EVENTS_COMPLETE_FAILED",
    "RECALL_EVENTS_SPEAK_FAILED",
    "RECALL_EVENTS_SEAM_FAILED",
    "RECALL_EVENTS_RESTARTED",
    "RECALL_EVENTS_CLOSED",
    "DEFAULT_MAX_SAMPLES",
    "DEFAULT_HEAD_START_S",
    "Recalled",
    "CompletionRequest",
    "RecallEventsConfig",
    "ReplyOutcome",
    "UnpromptedEvent",
    "UnpromptedOutcome",
    "Unprompted",
    "BackgroundRecall",
]

# ── where an arrival landed: exactly one per recall ──────────────────────


# ── what a completion request is for ─────────────────────────────────────


# ── why an arrival or an unprompted utterance was dropped (counted) ──────


# ── recorded through the record sink (C3) ────────────────────────────────


# ── data ─────────────────────────────────────────────────────────────────


# ── helpers ──────────────────────────────────────────────────────────────


# ── the unprompted-speech seam ───────────────────────────────────────────


# ── the orchestrator ─────────────────────────────────────────────────────
