"""The run controls' answer side (moved from :mod:`embodiment.runs.control`)."""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Optional

from embodiment.runs.client import CoreRefused
from embodiment.runs.control.common import (
    K_ANSWER,
    K_CHOICE_IDS,
    K_CONFLICT,
    K_DECISION,
    K_IDEMPOTENCY_KEY,
    K_RUN_ID,
    K_STATE,
    MAX_LABEL_CHARS,
    MAX_TASK_CHARS,
    REFUSE_BAD_ANSWER,
    REFUSE_NO_QUESTION,
    REMEMBERED,
    STATE_ANSWERED,
    _failed,
    _present,
    _text,
    check_answer,
    new_key,
    pending_of,
    refusal,
)
from embodiment.runs.gate import ANSWER as ANSWER_TOOL
from embodiment.runs.gate import APPROVAL_TEXT_DROPPED
from embodiment.runs.lane import REFUSE_CORE, REFUSE_NO_RUN, code_of


class _ControlAnswer:
    """A run's question: remembered answers, the pending one, the answer sent."""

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
