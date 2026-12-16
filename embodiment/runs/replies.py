"""What Gwen says after a refused run tool call, and the line that names a waiting question
(D5; the live test of 2026-12-13).

After a refused run tool call the model twice said something false ("the question was
closed meanwhile"). So the reply after such a round is a fixed, honest sentence for the
refusal's class, in the persona's language; the model's own words are dropped. And while
a run's question waits in the conversation, the tool line says plainly that an answer is
sent ONLY by calling ``answer_run`` and names the waiting run. A model can still claim an
action it did not take without calling any tool; the run-claim check
(:mod:`embodiment.runs.claims`, off by default) asks the decision model about such a reply
and adds :data:`CLAIM_CORRECTION` after it. Pure; never raises.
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
#: The core answered, and its answer was a refusal: sent, and not done.
REFUSED_BY_CORE = "refused-by-core"
#: The run book could not be written, or lacks what the call needs: nothing was sent.
RUN_BOOK = "run-book"
#: The call failed here, before any answer from the core: nothing is known to be sent.
FAILED_HERE = "failed-here"
#: Too long for the decision model to be shown whole: nothing was sent (review M2, PR 133).
TOO_LONG = "too-long"
#: No decision model is available, so run control is off: saying it again cannot help
#: (review S5 of PR 133).
NO_DECIDER = "no-decider"
KINDS = (
    NOT_CONFIRMED,
    WHICH,
    NO_ANSWER,
    SENT_NOT_CONFIRMED,
    DID_NOT_FIT,
    REFUSED_BY_CORE,
    RUN_BOOK,
    FAILED_HERE,
    TOO_LONG,
    NO_DECIDER,
)

#: A refusal code -> its class. A code not listed is DID_NOT_FIT. Only a code for a request
#: that was sent may have a class whose sentence says so (``tests/test_runs_reply_classes``
#: walks every declared code).
_KIND_OF = {
    "run-refused-not-confirmed": NOT_CONFIRMED,
    "run-refused-no-decider": NO_DECIDER,
    "run-refused-not-asked": NOT_CONFIRMED,
    "run-refused-not-operator-turn": NOT_CONFIRMED,
    "run-refused-too-long": TOO_LONG,
    "run-refused-unknown-run": WHICH,
    "run-refused-which-run": WHICH,
    "run-refused-no-question": WHICH,
    "run-refused-no-run": WHICH,
    "run-refused-finished": WHICH,
    "run-refused-core-unavailable": NO_ANSWER,
    # a read made before anything was sent (the run's questions) did not answer in time
    "run-refused-read-timeout": NO_ANSWER,
    "run-refused-by-core": REFUSED_BY_CORE,
    "run-refused-fault": FAILED_HERE,
    "run-refused-book": RUN_BOOK,
    "run-refused-no-token": RUN_BOOK,
    "run-sent-unconfirmed": SENT_NOT_CONFIRMED,
    # the lane's: a submit or a stop that was sent and not confirmed in time
    "run-refused-timeout": SENT_NOT_CONFIRMED,
    "run-refused-unconfirmed": SENT_NOT_CONFIRMED,
    "run-refused-bad-task": DID_NOT_FIT,
    "run-refused-not-allowed": DID_NOT_FIT,
    "run-refused-bad-message": DID_NOT_FIT,
    "run-refused-bad-answer": DID_NOT_FIT,
}
#: The codes given a class on purpose (the rest fall to DID_NOT_FIT).
CLASSIFIED = frozenset(_KIND_OF)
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
        REFUSED_BY_CORE: "מערכת ההרצות סירבה, אז זה לא בוצע.",
        RUN_BOOK: "לא שלחתי, כי ספר ההרצות שלי לא נשמר או חסר בו מה שצריך.",
        FAILED_HERE: "לא שלחתי, כי משהו נכשל אצלי.",
        TOO_LONG: "לא שלחתי, כי הבקשה ארוכה מכדי שאוכל לוודא את כולה. אפשר לומר אותה בקצרה?",
        NO_DECIDER: "לא שלחתי: השליטה בריצות כבויה, כי אין עכשיו מודל החלטה שיאשר בקשות.",
    },
    _ENGLISH: {
        NOT_CONFIRMED: (
            "I didn't send it: I couldn't confirm that you asked for it. Could you say it again?"
        ),
        WHICH: "I didn't send it: I don't know which run or question you mean.",
        NO_ANSWER: "I didn't send it: the control plane didn't answer.",
        SENT_NOT_CONFIRMED: "I sent it, but it wasn't confirmed. Please check the run.",
        DID_NOT_FIT: "I didn't send it: the request didn't fit.",
        REFUSED_BY_CORE: "The control plane refused it, so it wasn't done.",
        RUN_BOOK: "I didn't send it: my run book couldn't be saved or lacks what it needs.",
        FAILED_HERE: "I didn't send it: something failed on my side.",
        TOO_LONG: (
            "I didn't send it: it was too long for me to confirm in full. "
            "Could you say it more briefly?"
        ),
        NO_DECIDER: (
            "I didn't send it: run control is off because no decision model is available "
            "to confirm requests."
        ),
    },
}

#: What a run tool did in a turn (the lane's per-turn record), named in a reply that also
#: names a refusal.
ACTED_STARTED, ACTED_SENT = "started", "sent"
ACTED = {
    ACTED_STARTED: {_HEBREW: "התחלתי ריצה", _ENGLISH: "I started a run"},
    ACTED_SENT: {_HEBREW: "שלחתי לריצה", _ENGLISH: "I sent it to the run"},
}
#: A turn where one run tool call acted and another was refused: both are named.
MIXED_LINE = {
    _HEBREW: "{acted}. אבל בקשה אחרת לא עברה: {refusal}",
    _ENGLISH: "{acted}. But another request did not go through: {refusal}",
}

#: The correction the run-claim check adds after a reply that claimed a run action no tool
#: performed (:mod:`embodiment.runs.claims`): plain, and where to look.
CLAIM_CORRECTION = {
    _HEBREW: (
        "לשם הדיוק: לא התחלתי, לא עצרתי, לא הכוונתי ולא עניתי לאף ריצה עכשיו. "
        "מה שרץ מופיע בתצוגת הריצות."
    ),
    _ENGLISH: (
        "To be clear: no run was started, stopped, steered or answered just now. "
        "The Runs view shows what is running."
    ),
}

#: The correction when the reply it corrects is no longer Gwen's last row in the conversation
#: (the operator spoke again before the decision came): it says it corrects an earlier reply,
#: not the last one, so neither the operator nor the model reads it as correcting the later
#: reply. The page draws it under the reply it names by reference either way.
CLAIM_CORRECTION_LATE = {
    _HEBREW: (
        "תיקון לתשובה קודמת שלי בשיחה הזאת, לא לאחרונה: לא התחלתי, לא עצרתי, לא הכוונתי "
        "ולא עניתי לאף ריצה בתשובה ההיא. מה שרץ מופיע בתצוגת הריצות."
    ),
    _ENGLISH: (
        "A correction to an earlier reply of mine in this conversation, not my last one: no "
        "run was started, stopped, steered or answered in that reply. The Runs view shows "
        "what is running."
    ),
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


def claim_correction(language: str, *, late: bool = False) -> str:
    """:data:`CLAIM_CORRECTION` in *language* (English, else Hebrew: this module's rule), or
    :data:`CLAIM_CORRECTION_LATE` when the reply it corrects is no longer the last."""
    return (CLAIM_CORRECTION_LATE if late else CLAIM_CORRECTION)[_language(language)]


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


def mixed_reply(acted: Iterable[str], code: Optional[str], language: str) -> Optional[str]:
    """The reply for a turn in which *acted* happened and the call with *code* was
    refused: both named; ``None`` when nothing was refused."""
    refusal = honest_reply(code, language)
    if refusal is None:
        return None
    lang = _language(language)
    done = "; ".join(ACTED[kind][lang] for kind in acted if kind in ACTED)
    return MIXED_LINE[lang].format(acted=done, refusal=refusal) if done else refusal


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
    (``[5]`` of its tool counts moved) and a run tool call of this turn was refused, the
    fixed sentence that replaces the model's words; else ``None``. When another run tool
    call of the same turn started a run or sent something, the sentence names that too:
    a reply never denies what the turn did (review of t18, finding 3)."""
    if lane is None or len(after) < 6 or len(before) < 6 or after[5] == before[5]:
        return None
    acted, refused = lane.turn_outcome()
    return mixed_reply(acted, refused, language)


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
