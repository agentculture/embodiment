"""The run controls' result codes, limits and shared helpers (moved from
:mod:`embodiment.runs.control`, which re-exports them)."""

from __future__ import annotations

import uuid
from typing import Any, Optional

from embodiment.runs.client import CoreRefused
from embodiment.runs.lane import REFUSE_CORE, REFUSE_NO_RUN, REFUSE_UNAVAILABLE, CoreCall, code_of

REFUSE_FINISHED = "run-refused-finished"
REFUSE_NO_TOKEN = "run-refused-no-token"  # nosec B105 - a code, not a secret
REFUSE_BAD_MESSAGE = "run-refused-bad-message"
REFUSE_BAD_ANSWER = "run-refused-bad-answer"
REFUSE_NO_QUESTION = "run-refused-no-question"
REFUSE_WHICH_RUN = "run-refused-which-run"
#: A steer, a stop or an answer whose answer did not come in time: it was sent and may still
#: land (the lane's cancel says the same). Not a refusal: nothing is known to have failed.
SENT_UNCONFIRMED = "run-sent-unconfirmed"
#: A call that failed here, not at the core (an unexpected fault; recorded by the lane).
REFUSE_FAULT = "run-refused-fault"
#: A read (the run's questions, before an answer is sent) whose answer did not come in
#: time: nothing was sent. The lane's ``run-refused-timeout`` is a send not confirmed.
REFUSE_READ_TIMEOUT = "run-refused-read-timeout"

#: Success states of a response's ``state``.
STATE_STEERED, STATE_STOPPING, STATE_ANSWERED = "steered", "stopping", "answered"
#: A tool result's leading word names the outcome (the sent ones are in the tool module).
ALREADY_ANSWERED = "run-already-answered"

APPROVE, DENY = "approve", "deny"
#: Longest steer message and answer text, in characters: one spoken or typed instruction.
MAX_MESSAGE_CHARS = 4000
MAX_ANSWER_CHARS = 4000
MAX_CHOICE_IDS = 50
MAX_KEY_CHARS = 128
#: Texts the response carries, bounded (a run's own words are data, not a document).
MAX_QUESTION_CHARS = 2000
MAX_LABEL_CHARS = 200
MAX_TASK_CHARS = 300
#: How many answered and seen question ids are remembered (this process only).
REMEMBERED = 500

#: The core's refusal code -> the HTTP status the route answers.
_CORE_STATUS = {"invalid": 400, "not_found": 404, "conflict": 409, "denied": 403}
#: Fields of the run book's view that a response never carries: the submit's key (it
#: derives the stop's) and the event cursor.
_HIDDEN_VIEW = ("key", "cursor")
#: A tool result's hint after each refusal, so the model says the true thing.
HINTS = {
    REFUSE_NO_RUN: "there is no such unfinished run",
    REFUSE_FINISHED: "that run has finished",
    REFUSE_NO_TOKEN: "this run's token is not in the run book",
    REFUSE_READ_TIMEOUT: "the control plane did not answer in time, so nothing was sent",
    REFUSE_UNAVAILABLE: "the control plane is not reachable",
    REFUSE_CORE: "the control plane refused it",
    REFUSE_BAD_MESSAGE: "the message was empty or too long",
    REFUSE_BAD_ANSWER: "the answer does not fit the question",
    REFUSE_NO_QUESTION: "no such question is waiting",
    REFUSE_FAULT: "it failed here, before an answer from the control plane",
}


#: The keys of the core's objects and of the responses, named once.
K_CONFLICT = "conflict"
K_CHOICES = "choices"
K_APPROVAL = "approval"
K_FREE_TEXT = "free_text"
K_MULTIPLE = "multiple"
K_ANSWER = "answer"
K_CHOICE_IDS = "choice_ids"
K_DECISION = "decision"
K_ARRIVAL_ID = "arrival_id"
K_LEVEL = "level"
K_SOURCE = "source"
K_CONVERSATION_ID = "conversation_id"
K_RUN_ID = "run_id"
K_RECEIVED_AT = "received_at"
K_STATE = "state"
K_IDEMPOTENCY_KEY = "idempotency_key"


def refusal(code: str, status: int, **detail: Any) -> dict[str, Any]:
    """A refusal as a value: ``ok`` false, a declared ``code``, the HTTP status to answer."""
    return {"ok": False, "code": code, "http_status": status, **detail}


def new_key(verb: str) -> str:
    """A fresh idempotency key for one operator action (reused on that action's retries)."""
    return f"gwen-{verb}-{uuid.uuid4().hex}"


def _text(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def project_question(question: object) -> Optional[dict[str, Any]]:
    """A pending question as a page may read it: a whitelist, bounded, text as data."""
    if not isinstance(question, dict) or not isinstance(question.get("id"), str):
        return None
    choices = [
        {"id": _text(c.get("id"), MAX_LABEL_CHARS), "label": _text(c.get("label"), MAX_LABEL_CHARS)}
        for c in question.get(K_CHOICES) or []
        if isinstance(c, dict) and isinstance(c.get("id"), str)
    ]
    shown: dict[str, Any] = {
        "id": question["id"],
        "kind": K_APPROVAL if question.get("kind") == K_APPROVAL else "question",
        "text": _text(question.get("text"), MAX_QUESTION_CHARS),
        K_CHOICES: choices,
        K_FREE_TEXT: question.get(K_FREE_TEXT) is True,
        K_MULTIPLE: question.get(K_MULTIPLE) is True,
        "answer_by": _text(question.get("answer_by"), MAX_LABEL_CHARS),
    }
    if isinstance(question.get("tool"), str):
        shown["tool"] = _text(question["tool"], MAX_LABEL_CHARS)
    return shown


def pending_of(core_run: object) -> list[dict[str, Any]]:
    """The projected pending questions of a run object from the core."""
    raw = core_run.get("pending_questions") if isinstance(core_run, dict) else None
    shown = [project_question(q) for q in raw] if isinstance(raw, list) else []
    return [q for q in shown if q is not None]


def check_answer(
    question: dict[str, Any],
    answer: Optional[str],
    choice_ids: Optional[list[str]],
    decision: Optional[str],
) -> Optional[str]:
    """Why an answer does not fit the question (the core's rules), or ``None`` when it fits."""
    if question["kind"] == K_APPROVAL:
        if decision not in (APPROVE, DENY) or choice_ids:
            return "an approval takes approve or deny and no choices"
        return None
    if decision is not None:
        return "a question takes no decision"
    if answer is not None and not question[K_FREE_TEXT]:
        return "this question takes no free text"
    return _check_choices(question, choice_ids)


def _check_choices(question: dict[str, Any], choice_ids: Optional[list[str]]) -> Optional[str]:
    if not choice_ids:
        return None
    if len(set(choice_ids)) != len(choice_ids):
        return "a choice was given twice"
    known = {c["id"] for c in question[K_CHOICES]}
    if any(i not in known for i in choice_ids):
        return "a choice is not one of the question's"
    if len(choice_ids) > 1 and not question[K_MULTIPLE]:
        return "this question takes one choice"
    return None


def answer_parts(body: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The answer, choice ids and decision of a request body, or ``None`` when one is the
    wrong type or none was given (nothing to send)."""
    answer, ids, decision = body.get(K_ANSWER), body.get(K_CHOICE_IDS), body.get(K_DECISION)
    if answer is not None and (not isinstance(answer, str) or len(answer) > MAX_ANSWER_CHARS):
        return None
    if ids is not None and not _id_list(ids):
        return None
    if decision is not None and decision not in (APPROVE, DENY):
        return None
    if answer is None and not ids and decision is None:
        return None
    return {K_ANSWER: answer, K_CHOICE_IDS: ids or None, K_DECISION: decision}


def _id_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= MAX_CHOICE_IDS
        and all(isinstance(i, str) and 0 < len(i) <= MAX_LABEL_CHARS for i in value)
    )


def arrival_view(rec: dict[str, Any]) -> dict[str, Any]:
    """One arrival as the page reads it. ``text`` is untrusted: data, never a prompt."""
    return {
        "id": rec.get(K_ARRIVAL_ID),
        K_LEVEL: rec.get(K_LEVEL),
        "kind": rec.get("kind"),
        K_SOURCE: rec.get(K_SOURCE),
        "origin": rec.get("origin"),
        K_CONVERSATION_ID: rec.get(K_CONVERSATION_ID),
        K_RUN_ID: rec.get(K_RUN_ID),
        "text": rec.get("text"),
        "at": rec.get("at"),
        K_RECEIVED_AT: rec.get(K_RECEIVED_AT),
        "seen": bool(rec.get("seen")),
        "gone": bool(rec.get("gone")),
        # a completion read it (D5 t17); the page shows an unseen one not yet read as Queued
        "entered": rec.get("entered") is True,
    }


def _failed(call: CoreCall, *, sent: bool = False) -> Optional[dict[str, Any]]:
    """The refusal for a call that did not answer or was refused; ``None`` when it answered.
    A *sent* request (a steer, a stop, an answer) past its deadline was sent and may land."""
    if call.timed_out:
        return refusal(SENT_UNCONFIRMED if sent else REFUSE_READ_TIMEOUT, 504)
    exc = call.error
    if exc is None:
        return None
    if call.fault:
        return refusal(REFUSE_FAULT, 500)
    if isinstance(exc, CoreRefused):
        code = code_of(exc)
        return refusal(REFUSE_CORE, _CORE_STATUS.get(code, 502), core_code=code)
    return refusal(REFUSE_UNAVAILABLE, 503)


def _present(parts: dict[str, Any]) -> dict[str, Any]:
    """The answer's given parts only (the client refuses a body with none)."""
    return {k: v for k, v in parts.items() if v is not None}
