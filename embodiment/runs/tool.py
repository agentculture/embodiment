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
gateway's ``decider`` (:mod:`embodiment.runs.gate`): it reads the operator's own words of
this turn and the action the call would take (the task, the instruction, the answer and its
question, which run), and answers whether the person asked for this and whether the action
is what they asked for with nothing important added. Both must reach their thresholds;
anything else does not act and the result tells Gwen to ask the operator to say it again.
The decider never sees recalled memory, library text, mesh text, an arrival or anything
else from the prompt, so such text cannot make a call act, and a task it shaped into
something the operator did not ask for is refused by the second question. The decider can
be wrong: its accuracy is what the live measurement record says
(``docs/live-test-results/``), and Gwen's one-sentence announcement and "stop" remain the
operator's own check. It is a guardrail check, not authentication: the authority is the
turn being the operator's own.

Structure the tools still check themselves: a run to stop must exist before the decider is
asked, and an answer goes to one named question (with more than one waiting the run must be
named; :mod:`embodiment.runs.words`). An answer is confirmed too: the decider reads the
question's text, as data, and the operator's words, and is asked whether they answer it;
otherwise any sentence said while a question waits would become its answer.

Pure: the lane, the turn and the words are injected.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.runs import gate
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
REFUSE_BAD_TASK = "run-refused-bad-task"
REFUSE_BAD_CHOICE = "run-refused-not-allowed"

#: The longest task sent to the core (one spoken or typed request is far shorter).
MAX_TASK_CHARS = 4000
#: The whole of a tool call's time with the core: the decision and the call share it
#: (the lane's submit deadline, obligation o2). What the decision took is subtracted.
ACTION_BUDGET_S = 2.0
#: The least the call itself is given after a slow decision.
MIN_ACTION_BUDGET_S = 0.3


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
            result = tool(*args, **kwargs)
            self._lane.note_tool(result.startswith(STARTED_RESULT), result.startswith(SENT_RESULTS))
            return result

        return run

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
        """Ask the gate; "" when the call may act, else the tool result that says why not.
        Keeps what is left of the turn's budget for the call itself."""
        decision = self._lane.gate.decide(gate.Proposal(tool, here.words, action, question))
        spent = decision.latency_s or 0.0
        self._budget = max(MIN_ACTION_BUDGET_S, ACTION_BUDGET_S - spent)
        return "" if decision.allowed else self._lane.gate.refusal(decision)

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
        wanted = _named(run_id)
        if not self._lane.can_stop(wanted, here):
            return self._lane.cancel(wanted, here)  # the lane's own "no run to stop"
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

        def confirm(target: str) -> str:
            named = target if _named(run_id) else None
            action = gate.describe(STEER_RUN_TOOL_NAME, text, named)
            return self._confirm(here, STEER_RUN_TOOL_NAME, action)

        return self._words.steer(here, _named(run_id), message, confirm=confirm)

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

        def confirm(question: str, shown: str) -> str:
            action = gate.describe(ANSWER_RUN_TOOL_NAME, shown)
            return self._confirm(here, ANSWER_RUN_TOOL_NAME, action, question)

        named = [_named(v) for v in (run_id, question_id)]
        parts = {"answer": answer, "choices": choices, "decision": decision}
        return self._words.answer(here, *named, confirm=confirm, **parts)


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
        parameters=_schema({"run_id": _text(RUN_ID_DESCRIPTION)}, []),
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
                "run_id": _text(STEER_RUN_ID_DESCRIPTION),
            },
            ["message"],
        ),
        fn=tools.counted(tools.steer_run),
        description=STEER_RUN_DESCRIPTION,
    )
    properties = {
        "run_id": _text(ANSWER_RUN_ID_DESCRIPTION),
        "question_id": _text(ANSWER_QUESTION_DESCRIPTION),
        "answer": _text(ANSWER_TEXT_DESCRIPTION),
        "choices": {
            "type": "array",
            "items": {"type": "string"},
            "description": ANSWER_CHOICES_DESCRIPTION,
        },
        "decision": _choice(ANSWER_DECISION_DESCRIPTION, ("approve", "deny")),
    }
    answer = ToolSpec(
        name=ANSWER_RUN_TOOL_NAME,
        parameters=_schema(properties, []),
        fn=tools.counted(tools.answer_run),
        description=ANSWER_RUN_DESCRIPTION,
    )
    return steer, answer
