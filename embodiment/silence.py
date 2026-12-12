"""Chosen silence: the ``stay_silent(reason)`` tool and how a turn ends in it (issue 90).

A turn is never silent (:mod:`embodiment.turn`): an empty or unspeakable ending is a
recorded degradation and the fallback sentence is spoken instead, and a tool round whose
answer says nothing gets a fixed confirmation (``daemon/app.py`` ``_answer_tool_step``).
That rule was paid for (the ``t21`` step-2 defect, delta ``b4``) and it stays.

Gwen may still choose silence, and the only way is to say so: she calls
``stay_silent(reason)``. That tool finishes the turn, so the loop runs no further
step; :func:`chosen_silence` reads the finish back from the loop's outcome, and the
turn ends with no words, no fallback and no degradation. The host counts it and
publishes it as its own event (kind ``silence``) carrying the reason. Every other
empty ending keeps the never-silent rule: chosen and failed silence are told apart
only by the model having said which it meant.

No classifier and no heuristic decides it: the model does, guided by
:func:`prompt_line`.

This module holds the tool (:func:`register_stay_silent`), the finish detector
(:func:`chosen_silence`), the prompt rule, the marker a silent reply travels in
through ``-> str`` seams (:class:`SilentReply`), the event payload
(:func:`silence_event`) and the counter (:class:`SilenceCount`). It dials nothing
and holds no clock.
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from embodiment.loop import EXIT_FINISHED, LoopOutcome
from embodiment.tools import ToolRegistry, ToolSpec

__all__ = [
    "STAY_SILENT_TOOL_NAME",
    "STAY_SILENT_DESCRIPTION",
    "REASON_DESCRIPTION",
    "SILENCE_EVENT_KIND",
    "SILENCE_ACKNOWLEDGED",
    "MAX_REASON_CHARS",
    "PROMPT_LINE_HE",
    "PROMPT_LINE_EN",
    "SilentReply",
    "SilenceCount",
    "chosen_silence",
    "prompt_line",
    "register_stay_silent",
    "silence_event",
    "stay_silent",
]

#: The wire name the model calls.
STAY_SILENT_TOOL_NAME = "stay_silent"

#: The bus event kind a chosen silence is published as (``embodiment.bus.EVENT_KINDS``).
SILENCE_EVENT_KIND = "silence"

#: What the tool returns. The turn ends on it, so the model never reads it back.
SILENCE_ACKNOWLEDGED = "silent"

#: Cap on the reason the event carries: one short sentence is what is asked for.
MAX_REASON_CHARS = 300

STAY_SILENT_DESCRIPTION = (
    "Say nothing this turn. Call this instead of replying when silence is the right "
    "choice: the words were not addressed to you, or nothing needs to be said. The turn "
    "ends at once and nothing is spoken or written."
)
REASON_DESCRIPTION = "One short sentence: why silence is the right choice here."

#: The prompt rule, in Hebrew (the built-in persona's prompt language).
PROMPT_LINE_HE = (
    "יש לך כלי stay_silent עם reason. קראי לו במקום לענות כשהשתיקה היא הבחירה הנכונה: "
    "כשהדברים לא נאמרו אלייך (אנשים מדברים ביניהם בחדר), כשקרה משהו שלא צריך עליו "
    "מילים (למשל הגעה שגרתית), או כשהמשתמש ביקש לא להפריע. "
    "ב־reason כתבי משפט קצר למה. אחרי הקריאה לא ייאמר דבר. "
    "כשפונים אלייך או שואלים אותך, עני."
)
#: The prompt rule, in English (every other persona's tool language).
PROMPT_LINE_EN = (
    "You have a tool stay_silent with a reason. Call it instead of replying when silence "
    "is the right choice: the words were not addressed to you (people talking among "
    "themselves in the room), something happened that needs no words (for example a "
    "routine arrival), or the user asked not to be interrupted. In reason, write one "
    "short sentence saying why. After the call nothing is said. When you are addressed "
    "or asked something, answer."
)


class SilentReply(str):
    """The empty reply of a completion that chose silence.

    A ``str`` (always ``""``), so every seam typed ``-> str`` carries it unchanged; its
    own type, so the reply path tells it from an empty completion, which is a failure.
    Built only where a :class:`~embodiment.turn.TurnResult` says the turn chose silence.
    """

    __slots__ = ()

    def __new__(cls) -> "SilentReply":
        return super().__new__(cls, "")


def stay_silent(**_arguments: Any) -> str:
    """The tool. It does nothing: the turn ends on it, and :func:`chosen_silence` reads
    the reason from the call's arguments. Never raises, whatever the model sent."""
    return SILENCE_ACKNOWLEDGED


def register_stay_silent(registry: ToolRegistry) -> Optional[ToolSpec]:
    """Register ``stay_silent`` on *registry* (a finishing tool); ``None`` when present."""
    if STAY_SILENT_TOOL_NAME in registry:
        return None
    return registry.register(
        STAY_SILENT_TOOL_NAME,
        {
            "type": "object",
            "properties": {"reason": {"type": "string", "description": REASON_DESCRIPTION}},
            "required": ["reason"],
        },
        stay_silent,
        description=STAY_SILENT_DESCRIPTION,
        finishes=True,
    )


def chosen_silence(outcome: Optional[LoopOutcome]) -> Optional[str]:
    """The reason, when the loop finished through a successful ``stay_silent``; else ``None``.

    ``stay_silent`` is the only finishing tool a turn registers, so a finished loop with
    one successful call to it ended there. A call that failed (an unregistered name, a
    denied call) never finished anything and is not a silence.
    """
    if outcome is None or outcome.exit_reason != EXIT_FINISHED:
        return None
    for step in reversed(outcome.result.steps):
        if step.tool == STAY_SILENT_TOOL_NAME and step.ok:
            return _reason(step.arguments)
    return None


def prompt_line(language: str = "he") -> str:
    """The prompt rule, ``"he"`` or anything else (English)."""
    return PROMPT_LINE_HE if str(language).lower().startswith("he") else PROMPT_LINE_EN


def silence_event(reason: str, path: str) -> dict[str, Any]:
    """The ``silence`` event's data: the reason, capped, and the turn's path."""
    return {"reason": _cap(reason), "path": str(path)}


class SilenceCount:
    """The chosen-silence counter a host shows in its status. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._count = 0

    def note(self) -> int:
        """Count one chosen silence; return the new total."""
        with self._lock:
            self._count += 1
            return self._count

    @property
    def count(self) -> int:
        with self._lock:
            return self._count


def _reason(arguments: object) -> str:
    value = arguments.get("reason") if isinstance(arguments, dict) else None
    return _cap(value) if isinstance(value, str) else ""


def _cap(text: object) -> str:
    return str(text).strip()[:MAX_REASON_CHARS]
