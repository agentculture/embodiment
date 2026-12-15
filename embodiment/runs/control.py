"""What the page and the turn do to a run: read it, steer it, stop it, answer it, and read
the arrivals (D5 t16; claims c17, c79, h8, h62; obligations o4, o15).

One object, :class:`RunControl`, over the runs lane and the arrivals store. The HTTP routes
(:mod:`embodiment.http.server`) and the turn tools (:mod:`embodiment.runs.tool`) both call
it, so a click and a spoken word take the same path:

- **Every call to the core** goes through :meth:`~embodiment.runs.lane.RunsLane.call_core`:
  bounded by the lane's deadline, a refusal returned as a value with a declared code,
  never an exception to the route or the turn.
- **Steer, stop and answer** send the run's token, read from the run book at the moment of
  the call, and an idempotency key. The page may send the key of one operator action (so a
  retry of that click is the same request); without one a fresh key is made. A stop uses
  the lane's own key for the run, so a turn's stop and a page's stop are one cancel.
- **An answer goes once.** The core answers a question once and does not look an answer's
  key up: a second answer is a ``conflict``. Here a question this process saw answered, or
  that the core no longer lists as pending, is reported as ``answered`` (with the first
  outcome when this process sent it), and nothing is sent. A refusal the core's rules would
  make (the question's kind, choices, free text, one choice or many) is made here, before
  anything is sent.
- **By words** (:class:`embodiment.runs.words.ByWords`, over this object): an answer is
  never guessed. With one question waiting, in the conversation the run was asked
  from, it is that question's answer; with more than one waiting, or one from another
  conversation, nothing is sent until the run is named, and the refusal lists the runs.
- **Responses are built from the run book's view and a whitelist of the core's fields**:
  no token, the run's request or the core's own object ever reaches a response. The text of
  a question, an answer or an arrival is the run's: it is returned as data, and nothing here
  puts it into a prompt.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable, Optional

from embodiment.runs import book as book_module
from embodiment.runs import history
from embodiment.runs.client import CoreRefused
from embodiment.runs.gate import ANSWER as ANSWER_TOOL
from embodiment.runs.gate import APPROVAL_TEXT_DROPPED
from embodiment.runs.lane import (
    ARRIVAL_EVENT,
    REFUSE_CORE,
    REFUSE_NO_RUN,
    REFUSE_UNAVAILABLE,
    CoreCall,
    code_of,
)

#: Declared refusal codes the controls add to the lane's (``run-refused-*``).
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


class ArrivalsControl:
    """The arrivals read and "mark seen" over one arrivals store (review S1 of PR 133): the
    page uses them whenever the store exists, with the runs lane off too. *publish* sends a
    bus event (the runs lane's, or the daemon's own with the lane off)."""

    def __init__(
        self,
        arrivals: Any,
        publish: Callable[[str, dict[str, Any]], None],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._arrivals = arrivals
        self._publish = publish
        self._clock = clock

    def arrivals_after(
        self, after: Optional[str] = None, since: Optional[float] = None, unseen_only: bool = False
    ) -> dict[str, Any]:
        """The arrivals after the one named by id (every one, when that id is no longer
        kept: ``after_found`` false) or received after a time; oldest first."""
        found = self._arrivals.list(since=since, unseen_only=unseen_only)
        after_found = True
        if after is not None:
            everything = self._arrivals.list(since=since)
            ids = [a[K_ARRIVAL_ID] for a in everything]
            after_found = after in ids
            start = ids.index(after) + 1 if after_found else 0
            kept = {a[K_ARRIVAL_ID] for a in found}
            found = [a for a in everything[start:] if a[K_ARRIVAL_ID] in kept]
        return {
            "ok": True,
            "arrivals": [arrival_view(a) for a in found],
            "unseen": self._arrivals.unseen_count(),
            "after_found": after_found,
        }

    def mark_seen(self, ids: list[str]) -> dict[str, Any]:
        """Mark arrivals seen and publish each again with ``seen`` true, so open pages
        update. Unknown ids are ignored; only a change is published."""
        before = {i: self._arrivals.get(i) for i in ids}
        changed = self._arrivals.mark_seen(ids)
        for arrival_id, rec in before.items():
            if rec is not None and not rec["seen"]:
                self._publish(ARRIVAL_EVENT, self._seen_event(arrival_id, rec))
        return {"ok": True, "changed": changed, "unseen": self._arrivals.unseen_count()}

    def _seen_event(self, arrival_id: str, rec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": arrival_id,
            K_LEVEL: rec[K_LEVEL],
            K_SOURCE: rec[K_SOURCE],
            K_CONVERSATION_ID: rec.get(K_CONVERSATION_ID),
            "seen": True,
            "at": rec.get(K_RECEIVED_AT, self._clock()),
            K_RUN_ID: rec.get(K_RUN_ID),
        }


class RunControl:
    """The run controls over one lane and its arrivals store. Thread-safe."""

    def __init__(self, lane: Any, arrivals: Any, clock: Callable[[], float] = time.time) -> None:
        self._lane = lane
        self._book = lane.book
        self._clock = clock
        self._lock = threading.Lock()
        self._answered: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        #: The arrivals read and "mark seen", published through the lane (read at the call,
        #: so the daemon's later binding of the lane's hooks holds).
        self._arrivals_control = ArrivalsControl(
            arrivals, lambda kind, data: self._lane.publish_event(kind, data), clock
        )

    # -- reading ------------------------------------------------------------------------
    def _row(self, run: Any, core_run: Optional[dict[str, Any]]) -> dict[str, Any]:
        """One run: the book's view (no token, no key) and, when the core answered, its state
        and pending questions. Built field by field, never by passing the core's object on."""
        row = {k: v for k, v in run.view().items() if k not in _HIDDEN_VIEW}
        questions = pending_of(core_run)
        for question in questions:
            self._see(run.run_id, question["id"])
        core = core_run if isinstance(core_run, dict) else {}
        row.update(
            core_state=_text(core.get(K_STATE), MAX_LABEL_CHARS) or None,
            harness=_text(core.get("harness"), MAX_LABEL_CHARS) or None,
            task=_text(core.get("task"), MAX_TASK_CHARS) or None,
            pending_questions=questions,
            waiting=len(questions),
        )
        return row

    def list_runs(self) -> dict[str, Any]:
        """The runs of the book, newest first, each with the core's state and questions."""
        runs = [r for r in self._book.all() if r.run_id]
        runs.sort(key=lambda r: r.created_at, reverse=True)
        agent = self._lane.config.agent_id
        call = self._lane.call_core(lambda c: c.list_runs(agent_id=agent, limit=200), reader=True)
        listed = call.value.get("runs") if isinstance(call.value, dict) else None
        by_id = {r["id"]: r for r in listed or [] if isinstance(r, dict) and "id" in r}
        core = "ok" if call.error is None and not call.timed_out else "unavailable"
        return {
            "ok": True,
            "core": core,
            "runs": [self._row(r, by_id.get(r.run_id)) for r in runs],
        }

    def show(self, run_id: str) -> dict[str, Any]:
        """One run: its row, from the book and the core. The core down is ``core`` only."""
        run = self._book.get(run_id) if isinstance(run_id, str) else None
        if run is None or not run.run_id:
            return refusal(REFUSE_NO_RUN, 404)
        call = self._lane.call_core(lambda c: c.show(run.run_id), reader=True)
        core_run = call.value if isinstance(call.value, dict) else None
        gone = isinstance(call.error, CoreRefused) and code_of(call.error) == "not_found"
        core = "unavailable"
        if gone:
            core = "gone"
        elif core_run is not None:
            core = "ok"
        return {"ok": True, "core": core, "run": self._row(run, core_run)}

    def events(self, run_id: str) -> dict[str, Any]:
        """One run's History: its newest events, projected (:mod:`embodiment.runs.history`).

        One bounded read on the lane's deadline: the run's cursor, then the window after it.
        Unknown to the book: ``run-refused-no-run``; the core down or slow, a declared
        refusal; the core without the run, its own refusal."""
        run = self._book.get(run_id) if isinstance(run_id, str) else None
        if run is None or not run.run_id:
            return refusal(REFUSE_NO_RUN, 404)

        started_after: list[int] = [0]

        def read(client: Any) -> Any:
            shown = client.show(run.run_id)
            after = history.window_start(shown.get("cursor") if isinstance(shown, dict) else None)
            started_after[0] = after
            return client.read_events(run.run_id, after, history.WINDOW)

        call = self._lane.call_core(read, reader=True)
        failed = _failed(call)
        if failed is not None:
            return failed
        page = call.value if isinstance(call.value, dict) else {}
        events, truncated = history.project_events(page.get("events"), read_after=started_after[0])
        return {
            "ok": True,
            "core": "ok",
            "run_id": run.run_id,
            "events": events,
            "truncated": truncated,
        }

    # -- the shared start of steer, stop and answer ------------------------------------------
    def _unfinished(self, run_id: object) -> tuple[Optional[Any], Optional[dict[str, Any]]]:
        run = self._book.get(run_id) if isinstance(run_id, str) and run_id else None
        if run is None or not run.run_id:
            return None, refusal(REFUSE_NO_RUN, 404)
        if run.state != book_module.ACTIVE:
            return None, refusal(REFUSE_FINISHED, 409, state=run.state)
        return run, None

    def _with_token(self, run_id: object) -> tuple[Optional[Any], str, Optional[dict[str, Any]]]:
        run, refused = self._unfinished(run_id)
        if run is None:
            return None, "", refused
        token = self._book.token(run.run_id)
        if not token:
            return None, "", refusal(REFUSE_NO_TOKEN, 409)
        return run, token, None

    def unfinished_ids(self, conversation_id: Optional[str] = None) -> list[str]:
        """The ids of the unfinished runs (of one conversation, when named), oldest first."""
        return [
            r.run_id
            for r in self._book.unfinished()
            if r.run_id and conversation_id in (None, r.conversation_id)
        ]

    def latest_unfinished(self, conversation_id: str) -> Optional[str]:
        """The id of the latest unfinished run asked from *conversation_id*, if any."""
        mine = [r for r in self._book.unfinished() if r.conversation_id == conversation_id]
        return mine[-1].run_id if mine and mine[-1].run_id else None

    # -- steer and stop --------------------------------------------------------------------
    def check_steer(self, run_id: object, message: object) -> Optional[dict[str, Any]]:
        """The cheap checks of a steer (the message; the run unfinished, with its token), or
        ``None`` when it may be sent. Made before anything costly is asked."""
        text = message.strip() if isinstance(message, str) else ""
        if not text or len(text) > MAX_MESSAGE_CHARS:
            return refusal(REFUSE_BAD_MESSAGE, 400)
        run, _token, refused = self._with_token(run_id)
        return None if run is not None else refused or refusal(REFUSE_NO_RUN, 404)

    def steer(self, run_id: object, message: object, key: Optional[str] = None) -> dict[str, Any]:
        """Send a mid-run instruction. It lands in the running turn: it is not preemption."""
        refused = self.check_steer(run_id, message)
        if refused is not None:
            return refused
        text = message.strip() if isinstance(message, str) else ""
        run, token, _refused = self._with_token(run_id)
        key = key or new_key("steer")
        call = self._lane.call_core(
            lambda c: c.steer(run.run_id, text, run_token=token, idempotency_key=key)
        )
        failed = _failed(call, sent=True)
        if failed is not None:
            return failed
        replayed = isinstance(call.value, dict) and call.value.get("replayed") is True
        return {
            "ok": True,
            K_STATE: STATE_STEERED,
            K_RUN_ID: run.run_id,
            K_IDEMPOTENCY_KEY: key,
            "replayed": replayed,
        }

    def stop(self, run_id: object) -> dict[str, Any]:
        """Cancel a run. A run whose token never came back is cancelled as the socket's
        owner, which the run records (the lane's own rule)."""
        run, refused = self._unfinished(run_id)
        if run is None:
            return refused or refusal(REFUSE_NO_RUN, 404)
        token = self._book.token(run.run_id)
        options = {"reason": "the operator said stop", K_IDEMPOTENCY_KEY: f"{run.key}-cancel"}

        def cancel(client: Any) -> Any:
            if token:
                return client.cancel(run.run_id, run_token=token, **options)
            return client.cancel(run.run_id, without_token=True, **options)

        failed = _failed(self._lane.call_core(cancel), sent=True)
        if failed is not None:
            return failed
        return {"ok": True, K_STATE: STATE_STOPPING, K_RUN_ID: run.run_id}

    # -- answer -----------------------------------------------------------------------------
    def _see(self, run_id: str, question_id: str) -> None:
        self._keep(self._seen, (run_id, question_id), None)

    def _keep(self, table: OrderedDict, key: tuple[str, str], value: Any) -> None:
        with self._lock:
            table[key] = value
            while len(table) > REMEMBERED:
                table.popitem(last=False)

    def _answered_result(self, run_id: str, question_id: str, *, already: bool) -> dict[str, Any]:
        with self._lock:
            first = self._answered.get((run_id, question_id))
        return {
            "ok": True,
            K_STATE: STATE_ANSWERED,
            K_RUN_ID: run_id,
            "question_id": question_id,
            "already": already,
            "first": first,
        }

    def _is_answered(self, run_id: str, question_id: str) -> bool:
        with self._lock:
            return (run_id, question_id) in self._answered

    def answered_before(self, run_id: str, question_id: Optional[str] = None) -> bool:
        """Did this process answer *question_id* of the run (or, with none named, any of
        its questions)? What a spoken answer to nothing waiting reports as answered."""
        with self._lock:
            return any(r == run_id and question_id in (None, q) for r, q in self._answered)

    def _pending(self, run_id: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
        """The run's pending questions from the core, or the refusal that stopped the read."""
        call = self._lane.call_core(lambda c: c.show(run_id), reader=True)
        failed = _failed(call)
        if failed is not None:
            return [], failed
        questions = pending_of(call.value)
        for question in questions:
            self._see(run_id, question["id"])
        return questions, None

    def answer(
        self,
        run_id: object,
        question_id: object,
        parts: Optional[dict[str, Any]],
        key: Optional[str] = None,
        question: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Answer one pending question, once. An answered question reports ``answered`` and
        nothing is sent. *question* is the pending question when the caller read it just
        now (the turn's answer): the core is not asked for it again."""
        if parts is None or not isinstance(question_id, str) or not question_id:
            return refusal(REFUSE_BAD_ANSWER, 400)
        if isinstance(run_id, str) and self._is_answered(run_id, question_id):
            return self._answered_result(run_id, question_id, already=True)
        run, token, refused = self._with_token(run_id)
        if run is None:
            return self._answered_after_end(run_id, question_id, refused)
        if question is None or question.get("id") != question_id:
            question, refused = self._pending_one(run.run_id, question_id)
            if refused is not None:
                return refused
        if question is None:
            return self._not_waiting(run.run_id, question_id)
        misfit = check_answer(question, *(parts[k] for k in (K_ANSWER, K_CHOICE_IDS, K_DECISION)))
        if misfit is not None:
            return refusal(REFUSE_BAD_ANSWER, 400, reason=misfit)
        return self._send_answer(run.run_id, token, question_id, parts, key or new_key(K_ANSWER))

    def _pending_one(
        self, run_id: str, question_id: str
    ) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        questions, refused = self._pending(run_id)
        return next((q for q in questions if q["id"] == question_id), None), refused

    def _answered_after_end(
        self, run_id: object, question_id: str, refused: Optional[dict[str, Any]]
    ) -> dict[str, Any]:
        """A run that is no longer unfinished: a question this process answered is still
        reported as answered; any other is the refusal."""
        if isinstance(run_id, str) and self._is_answered(run_id, question_id):
            return self._answered_result(run_id, question_id, already=True)
        return refused or refusal(REFUSE_NO_RUN, 404)

    def _not_waiting(self, run_id: str, question_id: str) -> dict[str, Any]:
        """A question the core does not list: answered (or withdrawn) when this process saw
        it pending, else not a question of this run."""
        with self._lock:
            seen = (run_id, question_id) in self._seen
        if seen:
            return self._answered_result(run_id, question_id, already=True)
        return refusal(REFUSE_NO_QUESTION, 404)

    def _send_answer(
        self, run_id: str, token: str, question_id: str, parts: dict[str, Any], key: str
    ) -> dict[str, Any]:
        call = self._lane.call_core(
            lambda c: c.answer(
                run_id, question_id, run_token=token, idempotency_key=key, **_present(parts)
            )
        )
        if isinstance(call.error, CoreRefused) and code_of(call.error) == K_CONFLICT:
            return self._after_conflict(run_id, question_id)
        failed = _failed(call, sent=True)
        if failed is not None:
            return failed
        action = call.value.get("action") if isinstance(call.value, dict) else None
        outcome = action.get("outcome") if isinstance(action, dict) else None
        first = {"at": self._clock(), "outcome": _text(outcome, MAX_LABEL_CHARS) or "accepted"}
        self._keep(self._answered, (run_id, question_id), first)
        return {**self._answered_result(run_id, question_id, already=False), K_IDEMPOTENCY_KEY: key}

    def _after_conflict(self, run_id: str, question_id: str) -> dict[str, Any]:
        """The core said ``conflict``: the question has its answer (another device, or a
        retry of one that arrived), unless it still waits (then the run cannot take it)."""
        questions, refused = self._pending(run_id)
        if refused is not None:
            return refused
        if any(q["id"] == question_id for q in questions):
            return refusal(REFUSE_CORE, 409, core_code=K_CONFLICT)
        return self._answered_result(run_id, question_id, already=True)

    # -- the arrivals ---------------------------------------------------------------------------
    def arrivals_after(
        self, after: Optional[str] = None, since: Optional[float] = None, unseen_only: bool = False
    ) -> dict[str, Any]:
        """The arrivals after an id or a time (:meth:`ArrivalsControl.arrivals_after`)."""
        return self._arrivals_control.arrivals_after(after, since, unseen_only)

    def mark_seen(self, ids: list[str]) -> dict[str, Any]:
        """Mark arrivals seen (:meth:`ArrivalsControl.mark_seen`), published by the lane."""
        return self._arrivals_control.mark_seen(ids)

    # -- by words (the turn's tools) ---------------------------------------------------------
    def dropped_approval_text(self) -> None:
        """An approval by words came with free text, which was dropped before anything was
        sent (review M1 of PR 133): counted in the gate's status."""
        self._lane.gate.note(APPROVAL_TEXT_DROPPED)

    def refuse_too_long(self) -> str:
        """An answer by words with a part longer than the decider is shown: the gate's
        refusal, counted there; nothing is asked or sent (review M2 of PR 133)."""
        gate = self._lane.gate
        return gate.refusal(gate.too_long(ANSWER_TOOL))

    def waiting(self) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
        """Every question waiting on every unfinished run: ``{run, question, task}``."""
        runs = self._book.unfinished()

        def gather(client: Any) -> list[tuple[Any, Any]]:
            found = []
            for run in runs:
                try:
                    found.append((run, client.show(run.run_id)))
                except CoreRefused:
                    continue  # a run the core no longer has waits for nothing
            return found

        call = self._lane.call_core(gather, reader=True)
        failed = _failed(call)
        if failed is not None:
            return [], failed
        items = []
        for run, shown in call.value:
            for question in pending_of(shown):
                self._see(run.run_id, question["id"])
                task = _text(shown.get("task"), MAX_TASK_CHARS) if isinstance(shown, dict) else ""
                items.append({"run": run, "question": question, "task": task})
        return items, None


def _present(parts: dict[str, Any]) -> dict[str, Any]:
    """The answer's given parts only (the client refuses a body with none)."""
    return {k: v for k, v in parts.items() if v is not None}


def arrivals_controls(control: Optional[ArrivalsControl]) -> dict[str, Any]:
    """The arrivals read and "mark seen" ``Controls`` fields, for a store with the runs lane
    off; none without a store."""
    if control is None:
        return {}
    return {"arrivals_after": control.arrivals_after, "arrivals_seen": control.mark_seen}


def runs_controls(control: Optional[RunControl]) -> dict[str, Any]:
    """The ``Controls`` fields the run routes call, for one control; none when it is off."""
    if control is None:
        return {}
    return {
        "runs_list": control.list_runs,
        "run_show": control.show,
        "run_events": control.events,
        "run_steer": control.steer,
        "run_stop": control.stop,
        # The page's own answer (``POST /api/runs/{id}/answer``) is the operator's own typing
        # on the page, not the words path: what he types beside an approval's decision is
        # sent as he wrote it. Only an approval answered by words (a turn's ``answer_run``)
        # has the model's free text dropped (:meth:`embodiment.runs.words.ByWords.answer`).
        "run_answer": lambda run_id, question_id, body, key=None: control.answer(
            run_id, question_id, answer_parts(body), key
        ),
        "arrivals_after": control.arrivals_after,
        "arrivals_seen": control.mark_seen,
    }
