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
from collections import OrderedDict
from typing import Any, Callable, Optional

from embodiment.runs import book as book_module
from embodiment.runs.control.answer import (  # noqa: F401  # re-exported: the moved names
    _ControlAnswer,
)
from embodiment.runs.control.common import (  # noqa: F401  # re-exported: the moved names
    _CORE_STATUS,
    _HIDDEN_VIEW,
    ALREADY_ANSWERED,
    APPROVE,
    DENY,
    HINTS,
    K_ANSWER,
    K_APPROVAL,
    K_ARRIVAL_ID,
    K_CHOICE_IDS,
    K_CHOICES,
    K_CONFLICT,
    K_CONVERSATION_ID,
    K_DECISION,
    K_FREE_TEXT,
    K_IDEMPOTENCY_KEY,
    K_LEVEL,
    K_MULTIPLE,
    K_RECEIVED_AT,
    K_RUN_ID,
    K_SOURCE,
    K_STATE,
    MAX_ANSWER_CHARS,
    MAX_CHOICE_IDS,
    MAX_KEY_CHARS,
    MAX_LABEL_CHARS,
    MAX_MESSAGE_CHARS,
    MAX_QUESTION_CHARS,
    MAX_TASK_CHARS,
    REFUSE_BAD_ANSWER,
    REFUSE_BAD_MESSAGE,
    REFUSE_FAULT,
    REFUSE_FINISHED,
    REFUSE_NO_QUESTION,
    REFUSE_NO_TOKEN,
    REFUSE_READ_TIMEOUT,
    REFUSE_WHICH_RUN,
    REMEMBERED,
    SENT_UNCONFIRMED,
    STATE_ANSWERED,
    STATE_STEERED,
    STATE_STOPPING,
    _check_choices,
    _failed,
    _id_list,
    _present,
    _text,
    answer_parts,
    arrival_view,
    check_answer,
    new_key,
    pending_of,
    project_question,
    refusal,
)
from embodiment.runs.control.read import (  # noqa: F401  # re-exported: the moved names
    _ControlRead,
)
from embodiment.runs.lane import ARRIVAL_EVENT, REFUSE_NO_RUN


#: Declared refusal codes the controls add to the lane's (``run-refused-*``).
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


class RunControl(_ControlRead, _ControlAnswer):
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

    # -- the arrivals ---------------------------------------------------------------------------
    def arrivals_after(
        self, after: Optional[str] = None, since: Optional[float] = None, unseen_only: bool = False
    ) -> dict[str, Any]:
        """The arrivals after an id or a time (:meth:`ArrivalsControl.arrivals_after`)."""
        return self._arrivals_control.arrivals_after(after, since, unseen_only)

    def mark_seen(self, ids: list[str]) -> dict[str, Any]:
        """Mark arrivals seen (:meth:`ArrivalsControl.mark_seen`), published by the lane."""
        return self._arrivals_control.mark_seen(ids)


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
