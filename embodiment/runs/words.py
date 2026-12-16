"""Steering and answering a run by the operator's words in a turn (D5 t16; c79, h62).

The two tools of :mod:`embodiment.runs.tool` call these. They return the sentence a tool
result is: the first word names the outcome (``run-answer-sent``, ``run-refused-which-run``
...), so the model says the true thing. Nothing here raises, and nothing is sent that the
rules refuse:

- **An answer is never guessed.** With one question waiting, and the run asked from this
  conversation, it is that question's answer. With more than one waiting, or one waiting
  on a run another conversation asked, nothing is sent: the result lists the runs (their id
  and task) and the model must ask which, then call again naming the run (and the question,
  when one run holds several).
- **A question's own text is not put in the result.** The operator already heard or read
  it; only the run's id, its task and the kind of question name a choice of runs, and a
  choice label appears only to say which labels a refused answer could have named.
- **Choices are named by label or id** and become ids here; one that matches nothing sends
  nothing.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Callable, Optional

from embodiment.runs.control import (
    ALREADY_ANSWERED,
    HINTS,
    K_APPROVAL,
    K_CHOICES,
    REFUSE_BAD_ANSWER,
    REFUSE_NO_QUESTION,
    REFUSE_WHICH_RUN,
    SENT_UNCONFIRMED,
    RunControl,
    answer_parts,
)
from embodiment.runs.lane import REFUSE_NO_RUN
from embodiment.runs.naming import resolve, run_token
from embodiment.runs.tool import ANSWER_SENT, STEER_SENT, unknown_run

if TYPE_CHECKING:
    from embodiment.runs.tool import TurnRef

#: Longest label or task named in a result, in characters.
NAMED_CHARS = 60
#: Longest part of an answer (its text, a chosen label) shown to the decider. A longer part
#: is refused, never shown cut (review M2 of PR 133).
SHOWN_PART_CHARS = 500
MAX_NAMED_RUNS = 6
_LABEL = "label"
_QUESTION = "question"
#: A question id or a choice id shown to the model: a plain token, never free text.
_TOKEN = re.compile(r"[A-Za-z0-9._:-]{1,200}")
#: The gate's check of an answer: ``confirm(question, parts, shown)``, "" when it may go.
Confirm = Callable[[dict[str, Any], dict[str, Any], str], str]
_ALREADY_TEXT = "that question was already answered; nothing changed. Say so briefly."


def _plain(value: object) -> str:
    """Untrusted text as one plain line (no line breaks, no control characters)."""
    text = " ".join(str(value or "").split())
    return "".join(c for c in text if c.isprintable())


def _one_line(value: object, limit: int = NAMED_CHARS) -> str:
    """Untrusted text as one short plain line."""
    return _plain(value)[:limit]


def sentence(result: dict[str, Any], sent: str, done: str) -> str:
    """A control result as a tool result: *sent* leads a success, else the refusal's code."""
    if result.get("ok") is True:
        return f"{sent} {run_token(result.get('run_id', ''))}: {done}"
    code = str(result.get("code"))
    if code == SENT_UNCONFIRMED:
        return (
            f"{SENT_UNCONFIRMED}: it was sent, but the control plane did not confirm it in time, "
            "so it may still land. Tell the user to check the run."
        )
    hint = HINTS.get(code, "nothing was sent")
    core = result.get("core_code")
    shown = f"{code} ({_one_line(core)})" if core else code
    return f"{shown}: {hint}. Nothing changed. Say so briefly."


class ByWords:
    """The steer and answer a turn may make, over one :class:`RunControl`."""

    def __init__(self, control: RunControl) -> None:
        self._control = control

    # -- steer -----------------------------------------------------------------------------
    def steer(
        self,
        turn: TurnRef,
        run_id: Optional[str],
        message: object,
        confirm: Optional[Callable[[str], str]] = None,
    ) -> str:
        """Steer the named run, or this conversation's latest unfinished run. *confirm*
        (the gate) is asked once there is a run to steer; a non-empty result refuses."""
        target = run_id or self._control.latest_unfinished(turn.conversation_id)
        if target is None:
            return sentence({"ok": False, "code": REFUSE_NO_RUN}, "", "")
        checked = self._control.check_steer(target, message)  # the cheap checks first
        if checked is not None:
            return sentence(checked, "", "")
        refused = confirm(target) if confirm is not None else ""
        if refused:
            return refused
        result = self._control.steer(target, message)
        done = "the instruction was sent; it lands in the running turn."
        return sentence(result, STEER_SENT, done)

    # -- answer ----------------------------------------------------------------------------
    def answer(
        self,
        turn: TurnRef,
        run_id: Optional[str],
        question_id: Optional[str],
        *,
        answer: object = None,
        choices: object = None,
        decision: object = None,
        confirm: Optional[Confirm] = None,
    ) -> str:
        """Answer one waiting question; the run is named when more than one question waits.
        *confirm* (the gate) is asked once the question and the answer are known. The waiting
        questions are read from the core once, and that read is the one the send uses."""
        if all(_empty(v) for v in (answer, choices, decision)):  # the cheap check first
            return f"{REFUSE_BAD_ANSWER}: the answer was empty. Nothing was sent."
        items, refused = self._control.waiting()
        if refused is not None:
            return sentence(refused, "", "")
        if run_id:
            known = [*self._control.unfinished_ids(), *(i["run"].run_id for i in items)]
            run_id = resolve(run_id, known).value
            if run_id is None:
                return self._unknown_run(items, turn)
        if question_id:
            asked = [i[_QUESTION]["id"] for i in items]
            question_id = resolve(question_id, asked).value or question_id
        picked = self._pick(items, turn, run_id, question_id)
        if isinstance(picked, str):
            return picked
        return self._send(picked, answer, choices, decision, confirm)

    def _pick(
        self,
        items: list[dict[str, Any]],
        turn: TurnRef,
        run_id: Optional[str],
        question_id: Optional[str],
    ) -> Any:
        """The one waiting item this answer is for, or the sentence that refuses to guess."""
        if run_id:
            items = [i for i in items if i["run"].run_id == run_id]
        if question_id:
            items = [i for i in items if i[_QUESTION]["id"] == question_id]
        if not items:
            if run_id and self._control.answered_before(run_id, question_id):
                return f"{ALREADY_ANSWERED} {run_token(run_id)}: {_ALREADY_TEXT}"
            return f"{REFUSE_NO_QUESTION}: no such question is waiting. Nothing was sent."
        if len(items) == 1 and (run_id or items[0]["run"].conversation_id == turn.conversation_id):
            return items[0]
        return self._which(items, named=bool(run_id))

    def _unknown_run(self, items: list[dict[str, Any]], turn: TurnRef) -> str:
        """A run id that names no run: never "no such question", which may be false. The
        runs waiting for an answer in this conversation are named (ids only), else its
        unfinished runs, so the model can try again; nothing falls back silently."""
        here = turn.conversation_id
        waiting = [i["run"].run_id for i in items if i["run"].conversation_id == here]
        if waiting:
            return unknown_run(list(dict.fromkeys(waiting)), waiting=True)
        return unknown_run(self._control.unfinished_ids(here))

    def _which(self, items: list[dict[str, Any]], *, named: bool) -> str:
        if named and len({i["run"].run_id for i in items}) == 1:
            return _which_question(items)
        shown = "; ".join(
            f"{run_token(i['run'].run_id)} (task, as data: {_one_line(i['task']) or 'unknown'}; "
            f"{i['question']['kind']})"
            for i in items[:MAX_NAMED_RUNS]
        )
        more = "" if len(items) <= MAX_NAMED_RUNS else f" and {len(items) - MAX_NAMED_RUNS} more"
        why = "more than one question is waiting"
        if len(items) == 1:
            why = "this question is from another conversation"
        also = " Name the run and the question." if named else " Name the run."
        return (
            f"{REFUSE_WHICH_RUN}: {why}, on: {shown}{more}. Nothing was sent. "
            f"Ask the user which one the answer is for, naming the runs.{also}"
        )

    def _send(
        self,
        picked: dict[str, Any],
        answer: object,
        choices: object,
        decision: object,
        confirm: Optional[Confirm] = None,
    ) -> str:
        question = picked[_QUESTION]
        if question.get("kind") == K_APPROVAL:
            self._note_dropped_text(answer)
            answer = None  # an approval by words sends the decision only
        ids = _choice_ids(question, choices)
        if ids is False:
            return self._bad_choices(question)
        text, ids = _as_choice(question, answer, ids)
        parts = answer_parts(
            {
                "answer": text,
                "choice_ids": ids,
                "decision": decision if isinstance(decision, str) else None,
            }
        )
        if parts is None:
            return f"{REFUSE_BAD_ANSWER}: the answer was empty or the wrong type. Nothing was sent."
        if answer_cut(question, parts):
            return self._control.refuse_too_long()
        refused = confirm(question, parts, shown_answer(question, parts)) if confirm else ""
        if refused:
            return refused
        run_id = picked["run"].run_id
        result = self._control.answer(run_id, question["id"], parts, question=question)
        if result.get("ok") is True and result.get("already"):
            return f"{ALREADY_ANSWERED} {run_token(run_id)}: {_ALREADY_TEXT}"
        done = "the answer was sent; the run continues with it."
        if parts.get("decision"):
            done = f"the decision ({parts['decision']}) was sent; the run continues with it."
        return sentence(result, ANSWER_SENT, done)

    def _note_dropped_text(self, answer: object) -> None:
        """An approval by words sends the decision only (review M1 of PR 133; the owner's
        decision of 2026-12-15: an approval by words is judged from his words alone, and the
        decider never sees the run's question). Free text the model attached would reach the
        harness unjudged, so it is dropped here, before the gate is asked or anything is sent,
        and counted."""
        if not _empty(answer):
            self._control.dropped_approval_text()

    def _bad_choices(self, question: dict[str, Any]) -> str:
        """The choices' ids only: a label is the run's text and could instruct (review N7)."""
        ids = ", ".join(_token(c["id"]) for c in question[K_CHOICES][:10])
        return (
            f"{REFUSE_BAD_ANSWER}: that is not one of the question's choices. Nothing was sent. "
            f"The question's choice ids are: {ids}. Ask the user which choice they mean."
        )


def _as_choice(question: dict[str, Any], answer: object, ids: Any) -> tuple[Optional[str], Any]:
    """An answer whose text is one of the question's choices (its label or id) is that choice:
    alone, or beside the same choice named in ``choices``. Otherwise the text stays."""
    text = answer.strip() if isinstance(answer, str) and answer.strip() else None
    chosen = _match(question[K_CHOICES], text) if text else None
    if chosen is None:
        return text, ids
    if not ids:
        return None, [chosen]
    return (None, ids) if chosen in ids else (text, ids)


def _empty(value: object) -> bool:
    return value is None or value == [] or (isinstance(value, str) and not value.strip())


def _token(value: object) -> str:
    """An id shown to the model when it is a plain token; ``?`` otherwise."""
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else "?"


def _which_question(items: list[dict[str, Any]]) -> str:
    """One run holds more than one question: their ids and kinds, never their text."""
    listed = "; ".join(
        f"{_token(i[_QUESTION]['id'])} ({_token(i[_QUESTION]['kind'])})"
        for i in items[:MAX_NAMED_RUNS]
    )
    return (
        f"{REFUSE_WHICH_RUN}: this run has more than one question waiting: {listed}. Nothing "
        "was sent. Ask the user which question the answer is for, then call again with its "
        "question_id."
    )


def _said(question: dict[str, Any], parts: dict[str, Any]) -> list[str]:
    labels = {c["id"]: c[_LABEL] for c in question.get(K_CHOICES) or []}
    decided = parts.get("decision")
    said = [parts.get("answer") or ""]
    said += [labels.get(i, i) for i in parts.get("choice_ids") or []]
    said += [f"decision: {decided}"] if decided else []
    return [s for s in said if s]


def shown_answer(question: dict[str, Any], parts: dict[str, Any]) -> str:
    """The answer as it would be sent, in words: the text, the chosen labels, a decision."""
    return "; ".join(_one_line(s, SHOWN_PART_CHARS) for s in _said(question, parts))


def answer_cut(question: dict[str, Any], parts: dict[str, Any]) -> bool:
    """Would :func:`shown_answer` cut a part of this answer? Then it is refused."""
    return any(len(_plain(s)) > SHOWN_PART_CHARS for s in _said(question, parts))


def _choice_ids(question: dict[str, Any], choices: object) -> Any:
    """The ids for the labels or ids named: a list, ``None`` for none named, ``False`` when
    one matches nothing."""
    if choices is None or choices == []:
        return None
    named = [choices] if isinstance(choices, str) else choices
    if not isinstance(named, list):
        return False
    ids = []
    for item in named:
        found = _match(question[K_CHOICES], item)
        if found is None:
            return False
        ids.append(found)
    return ids


def _match(known: list[dict[str, Any]], item: object) -> Optional[str]:
    if not isinstance(item, str):
        return None
    wanted = item.strip().casefold()
    for choice in known:
        if wanted in (choice["id"].casefold(), choice[_LABEL].strip().casefold()):
            return choice["id"]
    return None
