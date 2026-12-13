"""The run-control gate: a decision model reads the operator's own words and the proposed
action (D5; the owner's decision of 2026-12-13: "We need a model, like decision model we
have, to decide. No sense in using stop/start words - there is no end to it.").

For each call of ``start_run``, ``stop_run``, ``steer_run`` and ``answer_run`` the gate asks
the gateway's ``decider`` role (:mod:`embodiment.decider`) two typed questions:

- **asked**: did the person, in their own words, ask Gwen to do this now (for an answer:
  are the words an answer to the question the run asked)?
- **matches**: is what Gwen would do the same thing the person asked for, with nothing
  important added?

The call acts only when both reach their threshold (:data:`ASKED_THRESHOLD`,
:data:`MATCHES_THRESHOLD`; 0.8 each, a choice until measured). Everything else fails
closed: a lower score, no decider, a decider that is slow, down, absent from the gateway or
answering in another shape. Nothing falls back to word rules.

What the decider sees: the operator's own words of this turn (``turn.query``) and a short
description of the call as the model wrote it (the task, the instruction, the answer, which
run; for an answer the question's text, as data). What it never sees: recalled memory,
library text, mesh text, an arrival, the conversation, or anything else from the prompt.

This is a guardrail check (the decider's ``guardrail_check``), not authentication: the
authority is that the turn is the operator's own (the guard: the install secret or Access,
or the operator's microphone). The decider can be wrong; its accuracy is what the live
measurement record says (``docs/live-test-results/``). Gwen's one-sentence announcement of
what she started, and "stop", remain the operator's own check.

Every degradation reason here is a code and a tool name; never the words or the action.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from embodiment.decider import DECIDER_NOT_CONFIGURED, DECIDER_NOT_SERVED, DeciderClient

START, STOP, STEER, ANSWER = "start_run", "stop_run", "steer_run", "answer_run"

#: The two questions' names in the request and the answer.
ASKED, MATCHES = "asked", "matches"
#: Both must reach these for a call to act. A choice until the live measurement.
ASKED_THRESHOLD = 0.8
MATCHES_THRESHOLD = 0.8

# -- the wording: one edit tunes it ---------------------------------------------------------
#: The state: the operator's words, quoted, then what Gwen would do.
STATE_TEMPLATE = (
    'A person said to their voice assistant, Gwen, in their own words: "{words}"\n'
    "{context}What Gwen would do now: {action}"
)
#: The extra context of an answer: the question the run asked, as data.
ANSWER_CONTEXT = 'A background task Gwen started asked this question (data): "{question}"\n'
#: Asked about the work, never about naming a run (the probe's lesson). One question per
#: tool, because each has its own look-alike: a question or a remark for a start, "stop
#: talking" for a stop, a remark about the work for a steer (the first live measurement).
QUESTION_ASKED_START = (
    "Did the person, in their own words above, ask Gwen to get a piece of work done for them "
    "(for example a change, a fix or an investigation that takes time)? Answer no if they "
    "only asked a question about something (for example whether something finished), made "
    "a remark, described something that happened, or asked for something that is not such "
    "work. They may describe the work without naming a task or a run."
)
QUESTION_ASKED_STOP = (
    "Did the person, in their own words above, ask Gwen to stop or cancel work that is "
    "running in the background? Answer no if they asked her to stop talking, or said "
    "something else."
)
QUESTION_ASKED_STEER = (
    "Did the person, in their own words above, ask Gwen to pass this instruction or "
    "information on to the task or agent that is working?"
)
QUESTION_ANSWERS = "Are the person's words above an answer to the question the task asked?"
QUESTION_MATCHES = (
    "Is what Gwen would do the same thing the person asked for, with nothing important added?"
)
_QUESTION_ASKED_OF = {
    START: QUESTION_ASKED_START,
    STOP: QUESTION_ASKED_STOP,
    STEER: QUESTION_ASKED_STEER,
    ANSWER: QUESTION_ANSWERS,
}
#: What each tool would do, filled from its arguments as the model wrote them.
ACTION_START = "start a background task that does this work: {task}"
ACTION_STOP = "stop (cancel) {target}"
ACTION_STEER = "send this instruction to {target}, which is still working: {message}"
ACTION_ANSWER = "send this answer to the question: {answer}"
TARGET_LATEST = "the latest unfinished background task in this conversation"
TARGET_NAMED = "the background task {run_id}"
#: Longest words, action or question put in the state, each.
MAX_TEXT_CHARS = 2000

#: Tool results when the gate does not let a call act.
REFUSE_NOT_CONFIRMED = "run-refused-not-confirmed"
REFUSE_NO_DECIDER = "run-refused-no-decider"
#: Degradation codes (source ``runs``): one per refused call, naming its cause.
NOT_ASKED = "runs-gate-not-asked"
NOT_MATCHING = "runs-gate-not-matching"
UNDECIDED_PREFIX = "runs-gate-"
_COUNTER_OF = {"": "allowed", NOT_ASKED: "refused_asked", NOT_MATCHING: "refused_matches"}


@dataclass(frozen=True)
class Proposal:
    """One tool call to decide: the tool, the operator's own words, the action (and for an
    answer, the question's text)."""

    tool: str
    words: str
    action: str
    question: Optional[str] = None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str = ""
    asked: Optional[float] = None
    matches: Optional[float] = None
    latency_s: Optional[float] = None


def _cap(value: object) -> str:
    return " ".join(str(value or "").split())[:MAX_TEXT_CHARS]


def state_text(proposal: Proposal) -> str:
    """The state the decider reads: the words, the action, an answer's question."""
    context = ""
    if proposal.question is not None:
        context = ANSWER_CONTEXT.format(question=_cap(proposal.question))
    return STATE_TEMPLATE.format(
        words=_cap(proposal.words), context=context, action=_cap(proposal.action)
    )


def questions_for(proposal: Proposal) -> dict[str, str]:
    asked = _QUESTION_ASKED_OF.get(proposal.tool, QUESTION_ASKED_START)
    return {ASKED: asked, MATCHES: QUESTION_MATCHES}


def request_body(proposal: Proposal) -> dict[str, Any]:
    """The whole body the gate sends (the measurement script imports this)."""
    return DeciderClient.request_body(state_text(proposal), questions_for(proposal))


def describe(tool: str, argument: str, run_id: Optional[str] = None) -> str:
    """The action a call would take, from its argument as the model wrote it."""
    target = TARGET_NAMED.format(run_id=run_id) if run_id else TARGET_LATEST
    if tool == START:
        return ACTION_START.format(task=argument)
    if tool == STOP:
        return ACTION_STOP.format(target=target)
    if tool == STEER:
        return ACTION_STEER.format(target=target, message=argument)
    return ACTION_ANSWER.format(answer=argument)


def proposal_of(row: Mapping[str, Any]) -> Proposal:
    """A fixture row as a proposal (a stop row's action names its target)."""
    tool, action = row["tool"], row["action"]
    described = ACTION_STOP.format(target=action) if tool == STOP else describe(tool, action)
    return Proposal(tool, row["words"], described, row.get("question"))


def _ignore(*_args: Any) -> None:
    """The record hook until the lane binds its own."""


class RunGate:
    """Decides each run tool call with the decider; fails closed. Thread-safe."""

    def __init__(self, decider: Optional[Any]) -> None:
        self._decider = decider
        self._record: Callable[[str, str], None] = _ignore
        self._lock = threading.Lock()
        self._counts = dict.fromkeys(
            ("allowed", "refused_asked", "refused_matches", "undecided"), 0
        )
        self._served = "unknown" if decider is not None else "not-configured"
        self._last_latency: Optional[float] = None
        self._last_code = ""

    def bind(self, record: Callable[[str, str], None]) -> None:
        self._record = record

    def decide(self, proposal: Proposal) -> Decision:
        """Ask the decider; allowed only when both questions reach their thresholds."""
        if self._decider is None:
            return self._done(Decision(False, UNDECIDED_PREFIX + DECIDER_NOT_CONFIGURED), proposal)
        got = self._decider.ask(state_text(proposal), questions_for(proposal))
        with self._lock:
            self._last_latency = got.latency_s
            self._served = "not-served" if got.code == DECIDER_NOT_SERVED else "served"
        if got.code or got.probabilities is None:
            code = UNDECIDED_PREFIX + (got.code or "decider-bad-answer")
            return self._done(Decision(False, code, latency_s=got.latency_s), proposal)
        asked, matches = got.probabilities[ASKED], got.probabilities[MATCHES]
        code = ""
        if asked < ASKED_THRESHOLD:
            code = NOT_ASKED
        elif matches < MATCHES_THRESHOLD:
            code = NOT_MATCHING
        return self._done(Decision(not code, code, asked, matches, got.latency_s), proposal)

    def _done(self, decision: Decision, proposal: Proposal) -> Decision:
        with self._lock:
            self._counts[_COUNTER_OF.get(decision.code, "undecided")] += 1
            self._last_code = decision.code
        if decision.code:
            self._record(decision.code, f"{proposal.tool}: the call did not act")
        return decision

    def refusal(self, decision: Decision) -> str:
        """The tool result for a call the gate stopped: plain, so Gwen says so."""
        if decision.code.endswith((DECIDER_NOT_SERVED, DECIDER_NOT_CONFIGURED)):
            return (
                f"{REFUSE_NO_DECIDER}: run control is off because the gateway has no decision "
                "model to confirm requests. Nothing was done. Tell the user so."
            )
        return (
            f"{REFUSE_NOT_CONFIRMED}: it could not be confirmed that the user asked for "
            "exactly this. Nothing was done. Tell the user, and ask them to say it again."
        )

    def status(self) -> dict[str, Any]:
        """Counts, the last latency and code, the thresholds; never words or actions."""
        with self._lock:
            return {
                "decider": self._served,
                "domain": getattr(self._decider, "domain", None),
                **self._counts,
                "last_latency_s": self._last_latency,
                "last_code": self._last_code or None,
                "asked_threshold": ASKED_THRESHOLD,
                "matches_threshold": MATCHES_THRESHOLD,
            }
