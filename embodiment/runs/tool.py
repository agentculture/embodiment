"""The run tools a turn is offered: ``start_run`` and ``stop_run`` (D5 t15; c12, c22, c56),
and, with the run controls bound, ``steer_run`` and ``answer_run`` (D5 t16; c79, h62).

Gwen starts a run from the operator's own spoken or typed words, at once and without
asking for confirmation, and says in one sentence what she started; "stop" in that
conversation cancels it (owner, q17). The work runs in the culture-agents core: these
tools only ask the runs lane (:mod:`embodiment.runs.lane`) to submit or cancel, within
the lane's own deadline, and return a value. They never raise into the turn.

Who may use them: only a turn that carries the operator's own words (spoken, typed, or a
clip recorded on the page; never a turn another agent started on the mesh, an uploaded file
or a turn the daemon starts). Whether a call acts is decided by a decision model, the
gateway's ``decider`` (:mod:`embodiment.runs.gate`). What it sees, each field
JSON-encoded in its own labelled block: the operator's own words of this turn for every
tool, and the action: the task (start), which run (stop), the instruction and which run
(steer), or the answer with the run's question (a text or choice answer). An approval is
decided on his words and ``approve`` or ``deny`` alone; the run's question is not sent. The
task and the instruction come from the model; a question's text and its choice labels come
from a run and are untrusted: the decider is told those blocks are written by software and
are judged, never obeyed. It answers whether the person asked for this and whether the
action is what they asked for with nothing important added. Both must reach their
thresholds; anything else does not act and the result tells Gwen to ask the operator to say
it again. It never sees recalled memory, library text, mesh text, an arrival's text or the
conversation, so such text cannot make a call act, and a task it shaped into something the
operator did not ask for is refused by the second question. The decider can
be wrong: its accuracy is what the live measurement record says
(``docs/live-test-results/``), and Gwen's one-sentence announcement and "stop" remain the
operator's own check. It is a guardrail check, not authentication: the authority is the
turn being the operator's own.

Structure the tools check themselves, before the decider is asked: a run to stop must
exist, a steer's message must fit and its run be in the book, an answer must hold something,
and it goes to one named question (with more than one waiting the run, and in one run the
question, must be named; :mod:`embodiment.runs.words`).

How long a call can take: the decision (``decider.DECIDER_DEADLINE_S``, 2.5 s) and the call
to the core (2 s) add up: about 4.5 s for start, stop and steer, about 6.5 s for an answer
(one read of the waiting questions, the decision, the send; 8.5 s after a ``conflict``).

Pure: the lane, the turn and the words are injected.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.runs import gate, naming, replies
from embodiment.tools import ToolSpec

START_RUN_TOOL_NAME = "start_run"
STOP_RUN_TOOL_NAME = "stop_run"
STEER_RUN_TOOL_NAME = "steer_run"
ANSWER_RUN_TOOL_NAME = "answer_run"
RUN_TOOL_NAMES = (
    START_RUN_TOOL_NAME,
    STOP_RUN_TOOL_NAME,
    STEER_RUN_TOOL_NAME,
    ANSWER_RUN_TOOL_NAME,
)

#: A tool result that starts with one of these acted: the run started, or a stop, a steer
#: or an answer was sent. Anything else is a refusal. The daemon counts them to confirm a
#: round the model said nothing after.
STARTED_RESULT = "run-started"
STEER_SENT = "run-steer-sent"
ANSWER_SENT = "run-answer-sent"
SENT_RESULTS = ("run-cancel-sent", STEER_SENT, ANSWER_SENT)

START_RUN_DESCRIPTION = (
    "Start a background run in the agents control plane for work that takes longer than "
    "this turn (code changes, investigations). Only when the user asks you to in this turn. "
    "It starts at once; then say in one short sentence what you started. The result "
    "arrives later."
)
TASK_DESCRIPTION = "What the run must do, written as a complete instruction from the user's words."
REPO_DESCRIPTION = "The repository to work in; leave it out for the default."
HARNESS_DESCRIPTION = "The coding agent to use; leave it out for the default."
STOP_RUN_DESCRIPTION = (
    "Stop (cancel) a run you started, when the user says stop in this turn. Without a "
    "run id, the latest unfinished run of this conversation is stopped."
)
RUN_ID_DESCRIPTION = "The run id to stop; leave it out for this conversation's latest run."
STEER_RUN_DESCRIPTION = (
    "Send an instruction to a run that is still working, when the user tells you to in "
    "this turn. It lands in the run's current turn; it does not interrupt it. Say in one "
    "short sentence that you sent it."
)
STEER_MESSAGE_DESCRIPTION = "The instruction, in the user's words, for the run."
STEER_RUN_ID_DESCRIPTION = "The run id; leave it out for this conversation's latest run."
ANSWER_RUN_DESCRIPTION = (
    "Answer a question a run is waiting on, with the user's own answer from this turn. "
    "With more than one question waiting you must name the run: if the result says which "
    "run, ask the user which one, then call again with its run_id. Never answer for the "
    "user and never pick a run yourself."
)
ANSWER_TEXT_DESCRIPTION = "The user's answer in their own words, when the question takes free text."
ANSWER_CHOICES_DESCRIPTION = "The choices the user picked, by label or id."
ANSWER_DECISION_DESCRIPTION = "For an approval only: approve or deny, as the user said."
ANSWER_RUN_ID_DESCRIPTION = "The run the answer is for; required when more than one waits."
ANSWER_QUESTION_DESCRIPTION = "The question id, when one run holds several."

#: A refusal returned to the model because the turn may not use the tool.
REFUSE_NOT_OPERATOR = "run-refused-not-operator-turn"
REFUSE_NOT_ASKED = "run-refused-not-asked"
#: A run id that names no unfinished run, or more than one.
REFUSE_UNKNOWN_RUN = "run-refused-unknown-run"
REFUSE_BAD_TASK = "run-refused-bad-task"
REFUSE_BAD_CHOICE = "run-refused-not-allowed"

#: The tools' run id parameter.
RUN_ID_PARAM = "run_id"
DECISION_PARAM = "decision"
#: The longest task sent to the core (one spoken or typed request is far shorter).
MAX_TASK_CHARS = 4000
#: A tool call's time with the core (the lane's submit deadline, obligation o2). The
#: decision before it has its own deadline (``decider.DECIDER_DEADLINE_S``, 2.5 s) and is
#: not subtracted: a slow decision must not starve the call it allowed. So a start, stop or
#: steer can take about 4.5 s, and an answer about 6.5 s (a read, the decision, the send).
ACTION_BUDGET_S = 2.0


@dataclass(frozen=True)
class TurnRef:
    """The operator turn a tool call belongs to: its conversation, its id, its words."""

    conversation_id: str
    turn_id: str
    words: str


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


def _text(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _choice(description: str, values: tuple[str, ...]) -> dict[str, Any]:
    return {**_text(description), "enum": list(values)}


class _RunTools:
    """The two tools' bodies over one lane and the turn they run in."""

    def __init__(self, lane: Any, turn: Callable[[], Optional[TurnRef]], words: Any = None) -> None:
        self._lane = lane
        self._turn = turn
        self._words = words
        self._budget = ACTION_BUDGET_S

    def counted(self, tool: Callable[..., str]) -> Callable[..., str]:
        """*tool*, counting each call and whether it acted, for the daemon's confirmation of
        a round the model said nothing after."""

        def run(*args: Any, **kwargs: Any) -> str:
            self._lane.begin_tool()
            result: Optional[str] = None
            try:
                result = tool(*args, **kwargs)
            finally:
                # Recorded as called even when the tool raised (review S6 of PR 133): a
                # raise may come after the core took the run, so the reply of this turn
                # must not be read by the run-claim check as one with no run tool call.
                self._note(tool.__name__, result)
            return result

        return run

    def _note(self, name: str, result: Optional[str]) -> None:
        """One run tool call of this turn: what it did, or (``None``: it raised) nothing
        known to have acted and no refusal."""
        text = result if isinstance(result, str) else ""
        refused = replies.refusal_code(text) if result is not None else None
        if refused is not None:
            self._lane.note_refusal(name, refused)
        here = self._turn()
        self._lane.note_tool(
            text.startswith(STARTED_RESULT),
            text.startswith(SENT_RESULTS),
            refused,
            turn=(here.conversation_id, here.turn_id) if here is not None else None,
        )

    def _operator(self, tool: str) -> tuple[Optional[TurnRef], str]:
        """The turn when it is the operator's own and holds words; else the refusal."""
        here = self._turn()
        if here is None:
            return None, self._lane.guarded(tool, REFUSE_NOT_OPERATOR)
        if not here.words.strip():
            return None, self._lane.guarded(tool, REFUSE_NOT_ASKED)
        return here, ""

    def _confirm(
        self, here: TurnRef, tool: str, action: str, question: Optional[str] = None
    ) -> str:
        """Ask the gate; "" when the call may act, else the tool result that says why not."""
        return self._decided(gate.Proposal(tool, here.words, action, question))

    def _decided(self, proposal: gate.Proposal) -> str:
        decision = self._lane.gate.decide(proposal)
        return "" if decision.allowed else self._lane.gate.refusal(decision)

    def _confirm_answer(
        self, here: TurnRef, question: dict[str, Any], parts: dict[str, Any], shown: str
    ) -> str:
        """An approval is decided on the operator's words and the decision alone (the run's
        question is not sent: :data:`~embodiment.runs.gate.APPROVAL_WITHOUT_QUESTION`); any
        other answer with the question as encoded context. An approval's *parts* hold the
        decision only: free text the model attached was dropped and counted before this is
        asked (:meth:`embodiment.runs.words.ByWords.answer`, review M1 of PR 133), so what
        is judged is what is sent."""
        text = str(question.get("text") or "")
        decided = parts.get(DECISION_PARAM)
        if question.get("kind") == "approval" and decided:
            return self._decided(gate.approval(here.words, decided, text))
        action = gate.describe(ANSWER_RUN_TOOL_NAME, shown)
        return self._confirm(here, ANSWER_RUN_TOOL_NAME, action, text)

    def _run_named(self, run_id: object, here: TurnRef) -> tuple[Optional[str], str]:
        """The unfinished run a given id names (:func:`naming.resolve`), ``None`` when none
        was given; or the refusal listing this conversation's unfinished runs."""
        given = _named(run_id)
        if given is None:
            return None, ""
        runs = self._lane.book.unfinished()
        found = naming.resolve(given, [r.run_id for r in runs if r.run_id])
        if found.value is not None:
            return found.value, ""
        mine = [r.run_id for r in runs if r.run_id and r.conversation_id == here.conversation_id]
        return None, unknown_run(mine)

    def start_run(
        self, task: object = "", repo: object = None, harness: object = None, **_ignored: Any
    ) -> str:
        here, refusal = self._operator(START_RUN_TOOL_NAME)
        if here is None:
            return refusal
        text = task.strip() if isinstance(task, str) else ""
        if not text or len(text) > MAX_TASK_CHARS:
            return self._lane.refused(REFUSE_BAD_TASK)
        config = self._lane.config
        chosen_repo = _pick(repo, config.repos)
        chosen_harness = _pick(harness, config.harnesses)
        if chosen_repo is None or chosen_harness is None:
            return self._lane.refused(REFUSE_BAD_CHOICE)
        refused = self._confirm(here, START_RUN_TOOL_NAME, gate.describe(START_RUN_TOOL_NAME, text))
        if refused:
            return refused
        return self._lane.submit(text, chosen_repo, chosen_harness, here, budget=self._budget)

    def stop_run(self, run_id: object = None, **_ignored: Any) -> str:
        here, refusal = self._operator(STOP_RUN_TOOL_NAME)
        if here is None:
            return refusal
        wanted, unknown = self._run_named(run_id, here)
        if unknown:
            return unknown
        if not self._lane.can_stop(wanted, here):
            return self._lane.nothing_to_stop()  # nothing is sent and nothing is asked
        action = gate.describe(STOP_RUN_TOOL_NAME, "", wanted)
        refused = self._confirm(here, STOP_RUN_TOOL_NAME, action)
        if refused:
            return refused
        return self._lane.cancel(wanted, here, budget=self._budget)

    def steer_run(self, message: object = "", run_id: object = None, **_ignored: Any) -> str:
        here, refusal = self._operator(STEER_RUN_TOOL_NAME)
        if here is None:
            return refusal
        text = message if isinstance(message, str) else ""
        wanted, unknown = self._run_named(run_id, here)
        if unknown:
            return unknown

        def confirm(target: str) -> str:
            named = target if wanted else None
            action = gate.describe(STEER_RUN_TOOL_NAME, text, named)
            return self._confirm(here, STEER_RUN_TOOL_NAME, action)

        return self._words.steer(here, wanted, message, confirm=confirm)

    def answer_run(
        self,
        run_id: object = None,
        question_id: object = None,
        answer: object = None,
        choices: object = None,
        decision: object = None,
        **_ignored: Any,
    ) -> str:
        here, refusal = self._operator(ANSWER_RUN_TOOL_NAME)
        if here is None:
            return refusal

        def confirm(question: dict[str, Any], parts: dict[str, Any], shown: str) -> str:
            return self._confirm_answer(here, question, parts, shown)

        named = [_named(v) for v in (run_id, question_id)]
        parts = {"answer": answer, "choices": choices, DECISION_PARAM: decision}
        return self._words.answer(here, *named, confirm=confirm, **parts)


def unknown_run(run_ids: list[str], *, waiting: bool = False) -> str:
    """The refusal for a run id that names no run (or more than one): the ids to use.
    *waiting*: the ids are the runs whose question waits in this conversation."""
    listed = " ".join(naming.run_token(r) for r in run_ids) or "none"
    which = (
        "The run waiting for an answer in this conversation is"
        if waiting
        else "The unfinished runs in this conversation are"
    )
    return (
        f"{REFUSE_UNKNOWN_RUN}: that run id is not known. {which}: {listed}. Nothing was "
        "sent. Call again with one of these ids exactly, or ask the user which run they mean."
    )


def _named(value: object) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _pick(value: object, allowed: tuple[str, ...]) -> Optional[str]:
    """The configured default for no value; the value when it is listed; else ``None``."""
    if value is None or value == "":
        return allowed[0] if allowed else None
    return value if isinstance(value, str) and value in allowed else None


def build_run_tools(
    lane: Any, turn: Callable[[], Optional[TurnRef]], words: Any = None
) -> tuple[ToolSpec, ...]:
    """``start_run`` and ``stop_run`` for one completion, closed over *lane* and *turn*;
    with *words* (:class:`~embodiment.runs.words.ByWords`), ``steer_run`` and ``answer_run``
    too."""
    tools = _RunTools(lane, turn, words)
    config = lane.config
    start = ToolSpec(
        name=START_RUN_TOOL_NAME,
        parameters=_schema(
            {
                "task": _text(TASK_DESCRIPTION),
                "repo": _choice(REPO_DESCRIPTION, config.repos),
                "harness": _choice(HARNESS_DESCRIPTION, config.harnesses),
            },
            ["task"],
        ),
        fn=tools.counted(tools.start_run),
        description=START_RUN_DESCRIPTION,
    )
    stop = ToolSpec(
        name=STOP_RUN_TOOL_NAME,
        parameters=_schema({RUN_ID_PARAM: _text(RUN_ID_DESCRIPTION)}, []),
        fn=tools.counted(tools.stop_run),
        description=STOP_RUN_DESCRIPTION,
    )
    if words is None:
        return start, stop
    return start, stop, *_control_specs(tools)


def _control_specs(tools: _RunTools) -> tuple[ToolSpec, ToolSpec]:
    """The steer and answer tools, offered with the run controls."""
    steer = ToolSpec(
        name=STEER_RUN_TOOL_NAME,
        parameters=_schema(
            {
                "message": _text(STEER_MESSAGE_DESCRIPTION),
                RUN_ID_PARAM: _text(STEER_RUN_ID_DESCRIPTION),
            },
            ["message"],
        ),
        fn=tools.counted(tools.steer_run),
        description=STEER_RUN_DESCRIPTION,
    )
    properties = {
        RUN_ID_PARAM: _text(ANSWER_RUN_ID_DESCRIPTION),
        "question_id": _text(ANSWER_QUESTION_DESCRIPTION),
        "answer": _text(ANSWER_TEXT_DESCRIPTION),
        "choices": {
            "type": "array",
            "items": {"type": "string"},
            "description": ANSWER_CHOICES_DESCRIPTION,
        },
        DECISION_PARAM: _choice(ANSWER_DECISION_DESCRIPTION, ("approve", "deny")),
    }
    answer = ToolSpec(
        name=ANSWER_RUN_TOOL_NAME,
        parameters=_schema(properties, []),
        fn=tools.counted(tools.answer_run),
        description=ANSWER_RUN_DESCRIPTION,
    )
    return steer, answer
