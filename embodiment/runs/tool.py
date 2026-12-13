"""The run tools a turn is offered: ``start_run`` and ``stop_run`` (D5 t15; c12, c22, c56).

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

Pure: the lane and the turn are injected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.tools import ToolSpec

START_RUN_TOOL_NAME = "start_run"
STOP_RUN_TOOL_NAME = "stop_run"
RUN_TOOL_NAMES = (START_RUN_TOOL_NAME, STOP_RUN_TOOL_NAME)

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
_ASKS = {START_RUN_TOOL_NAME: _START_ASKS, STOP_RUN_TOOL_NAME: _STOP_ASKS}


def operator_asks(tool: str, words: object) -> bool:
    """Do the operator's OWN words in this turn ask for *tool*? Biased to refusing."""
    text = " ".join(str(words or "").split()) if isinstance(words, str) else ""
    if not text or text.endswith("?"):
        return False
    for pattern in _NEGATED:
        text = pattern.sub(" ", text)
    return any(pattern.search(text) for pattern in _ASKS.get(tool, ()))


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


def _text(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _choice(description: str, values: tuple[str, ...]) -> dict[str, Any]:
    return {**_text(description), "enum": list(values)}


class _RunTools:
    """The two tools' bodies over one lane and the turn they run in."""

    def __init__(self, lane: Any, turn: Callable[[], Optional[TurnRef]]) -> None:
        self._lane = lane
        self._turn = turn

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


def _pick(value: object, allowed: tuple[str, ...]) -> Optional[str]:
    """The configured default for no value; the value when it is listed; else ``None``."""
    if value is None or value == "":
        return allowed[0] if allowed else None
    return value if isinstance(value, str) and value in allowed else None


def build_run_tools(lane: Any, turn: Callable[[], Optional[TurnRef]]) -> tuple[ToolSpec, ...]:
    """``start_run`` and ``stop_run`` for one completion, closed over *lane* and *turn*."""
    tools = _RunTools(lane, turn)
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
        fn=tools.start_run,
        description=START_RUN_DESCRIPTION,
    )
    stop = ToolSpec(
        name=STOP_RUN_TOOL_NAME,
        parameters=_schema({"run_id": _text(RUN_ID_DESCRIPTION)}, []),
        fn=tools.stop_run,
        description=STOP_RUN_DESCRIPTION,
    )
    return start, stop
