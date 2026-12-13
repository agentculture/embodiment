"""The operator-words gate: do the operator's own words in this turn ask Gwen to start,
stop or steer a run? (D5 t15; c12; the review's S2.)

The gate decides WHETHER a run may start, stop or be steered. It does not decide what the
run does: the task is written by the model (see :mod:`embodiment.runs.tool`).

A sentence counts only when it is a request addressed to Gwen:

- its verb is the first word of the sentence, after an optional "Gwen," and lead words
  ("please", "now", "ok"), or after a request form ("can / could / would / will you", "I
  want / need / would like you to", "go ahead and"; in Hebrew "את יכולה ל", "תוכלי ל",
  "אני רוצה ש"). So a noun ("the run finished"), a past or third-person form ("the run
  started", "הוא התחיל"), a sentence about the speaker ("I'll start cooking") and a
  negated sentence ("don't stop it", "I don't want you to stop it", "No need to start a
  run", "אל תעצרי", "לא צריך להריץ") never count: none of them opens with the verb;
- it is not a question: no question mark, and no interrogative or auxiliary first
  ("did", "is", "has", "when", "מתי", "האם" ...);
- its object fits the verb: a start's object is a run, a task, a job or an agent within
  its first words, or, for "run" / "תריצי", any description of the work; a stop's object
  is nothing at all, or a run, a task, a job, "it" or "that" ("stop talking" is no stop);
  a steer names the run it speaks to ("tell the run ...", "steer it ...").

Every sentence of the turn is tried; one that counts is enough. Biased to refusing: a
refused real request costs the operator one more sentence. Pure; never raises.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

START, STOP, STEER = "start_run", "stop_run", "steer_run"

_FLAGS = re.IGNORECASE | re.DOTALL

#: One sentence: up to its end mark (kept, so a question can be told by its mark).
_SENTENCE = re.compile(r"[^.!?;]+[.!?;]*")
#: "Gwen," and the lead words a request may open with.
_LEAD = re.compile(
    r"^(?:(?:hey|hi|ok|okay|so|and|then|now|please|alright|right|thanks|thank\s+you|"
    r"gwen|גוון|בבקשה|עכשיו|אז|טוב|יאללה)\b[\s,:]*)+",
    _FLAGS,
)
#: A sentence that opens with one of these asks something; it requests nothing.
_QUESTION = re.compile(
    r"^(?:did|do|does|is|are|was|were|has|have|had|am|when|what|why|how|where|who|whom|"
    r"which|whose|should|shall|must|might|may|"
    r"(?:can|could|would|will)\b(?!\s+you\b)|"
    r"מתי|האם|מה|למה|איך|איפה|מי|כמה|איזה|איזו|הא)\b",
    _FLAGS,
)
#: The request forms that may stand before the verb.
_REQUEST = re.compile(
    r"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|"
    r"i\s+(?:want|need|would\s+like)\s+you\s+to\s+|i['’]?d\s+like\s+you\s+to\s+|"
    r"go\s+ahead\s+and\s+|"
    r"את\s+יכולה\s+|תוכלי\s+|אני\s+(?:רוצה|צריך|צריכה)\s+(?=ש))",
    _FLAGS,
)

# -- objects --------------------------------------------------------------------------------
_WORK_EN = r"(?:runs?|task|job|agent|worker)"
_WORK_HE = r"(?:את\s+)?ה?(?:ריצה|הרצה|משימה|סוכן|עבודה)"
#: A start's object: a run, a task, a job or an agent within its first four words.
_START_OBJECT = re.compile(
    rf"^(?:\S+\s+){{0,3}}?(?:{_WORK_EN}\b|it\b|that\b|this\b|{_WORK_HE})", _FLAGS
)
#: A stop's object: a run, a task, a job, "it" or "that" (with a determiner or two).
_STOP_OBJECT = re.compile(
    rf"^(?:(?:the|that|this|my|your|current|last|latest|background)\s+){{0,3}}{_WORK_EN}\b|"
    rf"^(?:it|that|this|everything)\b|^{_WORK_HE}|^(?:את\s+זה|אותה|אותו|זה|הכל|הכול)",
    _FLAGS,
)
#: Words that may follow a bare stop without making it about something else.
_FILLER = re.compile(r"^(?:now|please|right\s+now|immediately|עכשיו|בבקשה|מיד)?[\s,.!]*$", _FLAGS)
#: The run a steer speaks to.
_RUN_REF = re.compile(rf"^(?:(?:the|that|this)\s+)?(?:{_WORK_EN}|it|that)\b|^{_WORK_HE}", _FLAGS)


def _anything(rest: str) -> bool:
    return bool(rest.strip(" ,.:;!-"))


def _start_object(rest: str) -> bool:
    return _START_OBJECT.match(rest.strip()) is not None


def _stop_object(rest: str) -> bool:
    rest = rest.strip()
    return _FILLER.match(rest) is not None or _STOP_OBJECT.match(rest) is not None


def _run_ref(rest: str) -> bool:
    return _RUN_REF.match(rest.strip()) is not None


@dataclass(frozen=True)
class _Verb:
    """A verb as the first word of a request, and what its object must be."""

    pattern: re.Pattern[str]
    fits: Callable[[str], bool]


def _verb(words: str, fits: Callable[[str], bool]) -> _Verb:
    """*words* (an alternation) at the very start, the rest of the sentence its object."""
    return _Verb(re.compile(rf"^(?:{words})(?:\b|(?=\s)|$)(?P<rest>.*)$", _FLAGS), fits)


#: Hebrew forms take an optional ו ("and") and, after "אני רוצה", an optional ש.
_HE = r"(?:ש?ו?)"
_VERBS: dict[str, tuple[_Verb, ...]] = {
    START: (
        _verb(r"run", _anything),
        _verb(r"start|launch|kick\s+off|spin\s+up|fire\s+off|dispatch|begin", _start_object),
        _verb(rf"{_HE}(?:תריצי|הריצי|להריץ)", _anything),
        _verb(rf"{_HE}(?:תפעילי|הפעילי|להפעיל|תתחילי|התחילי|להתחיל)", _start_object),
    ),
    STOP: (
        _verb(r"stop|cancel|abort|halt|kill|terminate", _stop_object),
        _verb(rf"{_HE}(?:תעצרי|עצרי|לעצור|תבטלי|בטלי|לבטל|תפסיקי|הפסיקי|להפסיק)", _stop_object),
    ),
    STEER: (
        _verb(r"steer|redirect|instruct|remind", _run_ref),
        _verb(
            rf"(?:tell|ask|have)\s+(?:(?:the|that|this)\s+)?(?:{_WORK_EN}|it)\b|"
            rf"let\s+(?:(?:the|that|this)\s+)?(?:{_WORK_EN}|it)\s+know",
            _anything,
        ),
        _verb(rf"{_HE}(?:תכווני|כווני|לכוון|תנחי|הנחי|להנחות)", _run_ref),
        _verb(rf"{_HE}(?:תגידי|תאמרי|תוסיפי|תבקשי)\s+ל(?:ריצה|הרצה|סוכן|משימה|ו|ה)\b", _anything),
    ),
}


def _request(sentence: str) -> str:
    """The sentence from its verb on, when it opens as a request; "" when it cannot."""
    text = sentence.strip()
    if not text or text.endswith("?"):
        return ""
    text = _LEAD.sub("", text, count=1).strip()
    if not text or _QUESTION.match(text):
        return ""
    return _REQUEST.sub("", text, count=1).strip()


def _counts(tool: str, sentence: str) -> bool:
    text = _request(sentence)
    for verb in _VERBS.get(tool, ()) if text else ():
        found = verb.pattern.match(text)
        if found is not None and verb.fits(found.group("rest")):
            return True
    return False


def only_questions(words: object) -> bool:
    """True when every sentence of *words* is a question (a mark, or an opening
    interrogative or auxiliary): such words answer nothing."""
    if not isinstance(words, str):
        return False
    sentences = [m.group(0).strip() for m in _SENTENCE.finditer(" ".join(words.split()))]
    sentences = [s for s in sentences if s.strip(" .!?;")]
    return bool(sentences) and all(_is_question(s) for s in sentences)


def _is_question(sentence: str) -> bool:
    text = _LEAD.sub("", sentence.strip(), count=1).strip()
    return sentence.endswith("?") or _QUESTION.match(text) is not None


def operator_asks(tool: str, words: object) -> bool:
    """Do the operator's OWN words in this turn ask for *tool*? Biased to refusing."""
    if not isinstance(words, str):
        return False
    text = " ".join(words.split())
    return any(_counts(tool, match.group(0)) for match in _SENTENCE.finditer(text))
