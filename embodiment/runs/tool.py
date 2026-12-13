"""The run tools a turn is offered: ``start_run`` and ``stop_run`` (D5 t15; c12, c22, c56),
and, with the run controls bound, ``steer_run`` and ``answer_run`` (D5 t16; c79, h62).

Gwen starts a run from the operator's own spoken or typed words, at once and without
asking for confirmation, and says in one sentence what she started; "stop" in that
conversation cancels it (owner, q17). The work runs in the culture-agents core: these
tools only ask the runs lane (:mod:`embodiment.runs.lane`) to submit or cancel, within
the lane's own deadline, and return a value. They never raise into the turn.

Who may start or stop a run is the set_todo_done rule the owner named for runs: only a
turn that carries the operator's own words (spoken or typed, never a turn another agent
started on the mesh), and only when those words ask for it in this turn. The model's
arguments never decide it: text that came from recalled memory, the library, a mesh
answer or a relayed event cannot start, steer, cancel or answer a run, because none of it
is the operator's words in this turn (:func:`operator_asks`). Biased to refusing: a
question never counts, and a negated ask ("don't stop it") is not an ask.

``steer_run`` follows the same rule (a steer stem in the operator's words). ``answer_run``
cannot: an answer is the operator's plain words ("blue", "yes"), with no stem. It needs an
operator turn whose words are not a question, and an approval's decision must match the
approve or deny the operator's words say. Which question the answer is for is never
guessed (:mod:`embodiment.runs.words`).

Pure: the lane, the turn and the words are injected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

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


@dataclass(frozen=True)
class TurnRef:
    """The operator turn a tool call belongs to: its conversation, its id, its words."""

    conversation_id: str
    turn_id: str
    words: str


#: What asks to START a run, in the operator's own words. A bare stem is enough; a
#: question or a negated phrase never counts (see :func:`operator_asks`).
_START_ASKS = (
    re.compile(r"\b(?:run|start|launch|dispatch|delegate|kick\s+off|spin\s+up)\b", re.I),
    # run / activate / start, as an imperative or an infinitive: תריצי, הריצי, להריץ ...
    re.compile(r"(?:^|\s)ו?(?:לה|ה|ת)(?:רי[צץ]|פעיל|תחיל)"),
)
#: What asks to STOP a run.
_STOP_ASKS = (
    re.compile(r"\b(?:stop|cancel|abort|halt|kill)\b", re.I),
    re.compile(r"(?:^|\s)ו?(?:ת?עצרי|לעצור|עצור|ת?בטלי|לבטל|ת?הפסיקי|להפסיק|די)(?:\s|$|[.!,])"),
)
#: A negated ask is not an ask ("don't stop it", "אל תעצרי"); removed before matching.
_NEGATED = (
    re.compile(r"\b(?:don['’]?t|do\s+not|never|no\s+need\s+to)\s+\w+", re.I),
    re.compile(r"(?:^|\s)(?:אל|לא)\s+\S+"),
)
#: What asks to STEER a run.
_STEER_ASKS = (
    re.compile(
        r"\b(?:steer|redirect|instruct|tell\s+(?:it|the\s+(?:run|agent))|"
        r"let\s+(?:it|the\s+(?:run|agent))\s+know|focus\s+on|switch\s+to|"
        r"change\s+(?:its|the)\s+(?:course|task|plan|approach)|also\s+(?:make|do|add|check))\b",
        re.I,
    ),
    re.compile(r"(?:^|\s)ו?(?:ת?כווני|ת?נחי|הנחי|תגידי|תאמרי|תוסיפי)(?:\s|$|[.!,])"),
)
_ASKS = {
    START_RUN_TOOL_NAME: _START_ASKS,
    STOP_RUN_TOOL_NAME: _STOP_ASKS,
    STEER_RUN_TOOL_NAME: _STEER_ASKS,
}
#: How the operator's words answer an approval. Deny wins: "no, don't" is a deny.
_DENY_WORDS = (
    re.compile(r"\b(?:no|nope|deny|denied|reject|refuse|don['’]?t|do\s+not|never)\b", re.I),
    re.compile(r"(?:^|\s)ו?(?:לא|אל|תדחי|דחי|אסור)(?:\s|$|[.!,])"),
)
_APPROVE_WORDS = (
    re.compile(
        r"\b(?:yes|yeah|yep|approve|approved|allow|go\s+ahead|go\s+for\s+it|do\s+it|ok|okay|"
        r"sure|fine)\b",
        re.I,
    ),
    re.compile(r"(?:^|\s)ו?(?:כן|אשרי|תאשרי|מאשר|מאשרת|בסדר|סבבה|קדימה)(?:\s|$|[.!,])"),
)
#: The longest turn whose words are taken as an answer (one answer is far shorter).
MAX_ANSWER_WORDS_CHARS = 2000


def operator_asks(tool: str, words: object) -> bool:
    """Do the operator's OWN words in this turn ask for *tool*? Biased to refusing."""
    text = " ".join(str(words or "").split()) if isinstance(words, str) else ""
    if not text or text.endswith("?"):
        return False
    for pattern in _NEGATED:
        text = pattern.sub(" ", text)
    return any(pattern.search(text) for pattern in _ASKS.get(tool, ()))


def operator_answers(words: object) -> bool:
    """Are the operator's words in this turn an answer, not a question? Biased to refusing."""
    text = " ".join(words.split()) if isinstance(words, str) else ""
    return 0 < len(text) <= MAX_ANSWER_WORDS_CHARS and not text.endswith("?")


def stance(words: object) -> Optional[str]:
    """``approve`` or ``deny`` when the operator's words say it, else ``None``."""
    text = " ".join(words.split()) if isinstance(words, str) else ""
    if any(p.search(text) for p in _DENY_WORDS):
        return "deny"
    return "approve" if any(p.search(text) for p in _APPROVE_WORDS) else None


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

    def counted(self, tool: Callable[..., str]) -> Callable[..., str]:
        """*tool*, counting each call and whether it acted, for the daemon's confirmation of
        a round the model said nothing after."""

        def run(*args: Any, **kwargs: Any) -> str:
            result = tool(*args, **kwargs)
            self._lane.note_tool(result.startswith(STARTED_RESULT), result.startswith(SENT_RESULTS))
            return result

        return run

    def _allowed(self, tool: str) -> tuple[Optional[TurnRef], str]:
        """The turn when it may use *tool*; else ``None`` and the refusal (recorded)."""
        here = self._turn()
        if here is None:
            return None, self._lane.guarded(tool, REFUSE_NOT_OPERATOR)
        if not operator_asks(tool, here.words):
            return None, self._lane.guarded(tool, REFUSE_NOT_ASKED)
        return here, ""

    def start_run(
        self, task: object = "", repo: object = None, harness: object = None, **_ignored: Any
    ) -> str:
        here, refusal = self._allowed(START_RUN_TOOL_NAME)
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
        return self._lane.submit(text, chosen_repo, chosen_harness, here)

    def stop_run(self, run_id: object = None, **_ignored: Any) -> str:
        here, refusal = self._allowed(STOP_RUN_TOOL_NAME)
        if here is None:
            return refusal
        wanted = run_id.strip() if isinstance(run_id, str) and run_id.strip() else None
        return self._lane.cancel(wanted, here)

    def steer_run(self, message: object = "", run_id: object = None, **_ignored: Any) -> str:
        here, refusal = self._allowed(STEER_RUN_TOOL_NAME)
        if here is None:
            return refusal
        wanted = run_id.strip() if isinstance(run_id, str) and run_id.strip() else None
        return self._words.steer(here, wanted, message)

    def answer_run(
        self,
        run_id: object = None,
        question_id: object = None,
        answer: object = None,
        choices: object = None,
        decision: object = None,
        **_ignored: Any,
    ) -> str:
        here = self._turn()
        if here is None:
            return self._lane.guarded(ANSWER_RUN_TOOL_NAME, REFUSE_NOT_OPERATOR)
        if not operator_answers(here.words) or (decision and decision != stance(here.words)):
            return self._lane.guarded(ANSWER_RUN_TOOL_NAME, REFUSE_NOT_ASKED)
        named = [_named(v) for v in (run_id, question_id)]
        parts = {"answer": answer, "choices": choices, "decision": decision}
        return self._words.answer(here, *named, **parts)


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
