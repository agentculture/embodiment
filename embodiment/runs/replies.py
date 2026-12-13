"""What Gwen says after a refused run tool call, and the line that names a waiting question
(D5; the live test of 2026-12-13).

After a refused run tool call the model twice said something false ("the question was
closed meanwhile"). So the reply after such a round is a fixed, honest sentence for the
refusal's class, in the persona's language; the model's own words are dropped. And while
a run's question waits in the conversation, the tool line says plainly that an answer is
sent ONLY by calling ``answer_run`` and names the waiting run. A model can still claim an
action it did not take without calling any tool: that remains possible (a known limit).
Pure; never raises.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Optional

from embodiment.runs.naming import run_token

#: The classes of a refusal, each with its own sentence.
NOT_CONFIRMED = "not-confirmed"
WHICH = "which"
NO_ANSWER = "no-answer"
SENT_NOT_CONFIRMED = "sent-not-confirmed"
DID_NOT_FIT = "did-not-fit"
KINDS = (NOT_CONFIRMED, WHICH, NO_ANSWER, SENT_NOT_CONFIRMED, DID_NOT_FIT)

#: A refusal code -> its class. A code not listed is DID_NOT_FIT.
_KIND_OF = {
    "run-refused-not-confirmed": NOT_CONFIRMED,
    "run-refused-no-decider": NOT_CONFIRMED,
    "run-refused-not-asked": NOT_CONFIRMED,
    "run-refused-not-operator-turn": NOT_CONFIRMED,
    "run-refused-unknown-run": WHICH,
    "run-refused-which-run": WHICH,
    "run-refused-no-question": WHICH,
    "run-refused-no-run": WHICH,
    "run-refused-finished": WHICH,
    "run-refused-core-unavailable": NO_ANSWER,
    "run-refused-by-core": NO_ANSWER,
    "run-refused-fault": NO_ANSWER,
    "run-refused-no-token": NO_ANSWER,
    "run-sent-unconfirmed": SENT_NOT_CONFIRMED,
    "run-refused-timeout": SENT_NOT_CONFIRMED,
    "run-refused-unconfirmed": SENT_NOT_CONFIRMED,
}
#: Results that acted, or report an action already taken or to come: not refusals.
NOT_REFUSALS = (
    "run-started",
    "run-cancel-sent",
    "run-steer-sent",
    "run-answer-sent",
    "run-already-answered",
    "run-cancel-pending",
)
_CODE = re.compile(r"run-[a-z]+(?:-[a-z]+)*")
_HEBREW, _ENGLISH = "he", "en"

#: The fixed sentences, Hebrew (the built-in persona's) and English.
SENTENCES = {
    _HEBREW: {
        NOT_CONFIRMED: "לא שלחתי, כי לא הצלחתי לוודא שביקשת את זה. אפשר לומר את זה שוב?",
        WHICH: "לא שלחתי, כי לא ברור לי לאיזו ריצה או שאלה התכוונת.",
        NO_ANSWER: "לא שלחתי, כי מערכת ההרצות לא ענתה.",
        SENT_NOT_CONFIRMED: "שלחתי, אבל לא קיבלתי אישור. כדאי לבדוק את הריצה.",
        DID_NOT_FIT: "לא שלחתי, כי הבקשה לא התאימה.",
    },
    _ENGLISH: {
        NOT_CONFIRMED: (
            "I didn't send it: I couldn't confirm that you asked for it. Could you say it again?"
        ),
        WHICH: "I didn't send it: I don't know which run or question you mean.",
        NO_ANSWER: "I didn't send it: the control plane didn't answer.",
        SENT_NOT_CONFIRMED: "I sent it, but it wasn't confirmed. Please check the run.",
        DID_NOT_FIT: "I didn't send it: the request didn't fit.",
    },
}

#: The tool line while a question waits, per language.
WAITING_LINE = {
    _HEBREW: (
        "שאלה של ריצה ממתינה לתשובה {runs}. תשובה נשלחת רק בקריאה לכלי answer_run; "
        "לומר שהיא נשלחה בלי לקרוא לכלי אינו נכון."
    ),
    _ENGLISH: (
        "A run's question is waiting for an answer {runs}. An answer is sent ONLY by "
        "calling answer_run; saying it was sent without calling the tool is false."
    ),
}


def _language(language: str) -> str:
    return _ENGLISH if language == _ENGLISH else _HEBREW


def code_of(result: object) -> Optional[str]:
    """The leading code of a run tool's result, or ``None``."""
    found = _CODE.match(result) if isinstance(result, str) else None
    return found.group(0) if found else None


def refusal_code(result: object) -> Optional[str]:
    """The code of a result that did not act (a refusal, or sent but not confirmed)."""
    code = code_of(result)
    return None if code is None or code in NOT_REFUSALS else code


def kind_of(code_or_result: object) -> Optional[str]:
    """The refusal's class, or ``None`` for a result that acted."""
    code = refusal_code(code_or_result)
    return None if code is None else _KIND_OF.get(code, DID_NOT_FIT)


def honest_reply(code: Optional[str], language: str) -> Optional[str]:
    """The fixed sentence for a refused call's *code*, in *language*; ``None`` if it acted."""
    kind = kind_of(code)
    return None if kind is None else SENTENCES[_language(language)][kind]


def waiting_line(run_ids: Iterable[str], language: str) -> str:
    """The tool line naming the runs whose question waits; "" when none does."""
    runs = " ".join(run_token(r) for r in run_ids)
    return WAITING_LINE[_language(language)].format(runs=runs) if runs else ""


def waiting_runs(
    arrivals: Iterable[dict[str, Any]],
    conversation: str,
    *,
    unfinished: set[str],
    answered: Callable[[str], bool],
) -> list[str]:
    """The unfinished runs of *conversation* with a question arrival not answered from here,
    each once, oldest first (the daemon's own rule for "still waiting")."""
    found: list[str] = []
    for arrival in arrivals:
        run_id = arrival.get("run_id")
        if (
            arrival.get("kind") == "question"
            and arrival.get("conversation_id") == conversation
            and run_id in unfinished
            and run_id not in found
            and not answered(run_id)
        ):
            found.append(run_id)
    return found


def honest_after(
    lane: Any, before: tuple[int, ...], after: tuple[int, ...], language: str
) -> Optional[str]:
    """The daemon's ``_answer_tool_step`` asks this: when a run tool ran in this round
    (``[5]`` of its tool counts moved) and this thread's last run tool call was refused,
    the fixed sentence that replaces the model's words; else ``None``."""
    if lane is None or len(after) < 6 or len(before) < 6 or after[5] == before[5]:
        return None
    return honest_reply(lane.last_tool_code(), language)


def prompt_line(lane: Any, arrivals: Any, control: Any, turn: Any, language: str) -> str:
    """The tool line for this operator turn while a run's question waits in its
    conversation; "" otherwise (no lane, no operator turn, nothing waiting)."""
    if lane is None or arrivals is None or turn is None:
        return ""
    unfinished = {r.run_id for r in lane.book.unfinished() if r.run_id}
    answered = control.answered_before if control is not None else (lambda _run_id: False)
    waiting = waiting_runs(
        arrivals.list(), turn.conversation_id, unfinished=unfinished, answered=answered
    )
    return waiting_line(waiting, language)
