"""The run tools and their configuration (D5 t15; c12, h6).

Nothing is dispatched with the default configuration; the names are set together or the
lane is off with a declared code; ``start_run`` and ``stop_run`` act only when the decider
(a fake here) confirms that the operator's own words in this turn asked for that action.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Optional

import pytest

from embodiment.runs import config as config_module
from embodiment.runs import gate as gate_module
from embodiment.runs import tool as tool_module
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import START_RUN_TOOL_NAME, STOP_RUN_TOOL_NAME, TurnRef
from tests.runs_fakes import AGENT, HARNESS, REPO, FakeDecider, gate_for

FULL = {
    config_module.ENV_AGENT: AGENT,
    config_module.ENV_HARNESS: f"{HARNESS}, claude-code",
    config_module.ENV_REPOS: REPO,
}


class TestConfig:
    def test_the_default_is_off_with_no_error(self) -> None:
        config = RunsConfig.from_env({})
        assert config.enabled is False
        assert config.error is None

    def test_all_three_names_turn_it_on(self) -> None:
        config = RunsConfig.from_env(FULL)
        assert config.enabled is True
        assert config.harnesses == (HARNESS, "claude-code")
        assert config.repos == (REPO,)
        assert config.socket is None

    def test_the_socket_is_read_when_given(self) -> None:
        config = RunsConfig.from_env({**FULL, config_module.ENV_SOCKET: "/run/core.sock"})
        assert config.socket == "/run/core.sock"

    @pytest.mark.parametrize("missing", config_module.REQUIRED_ENV)
    def test_a_partial_set_is_off_and_says_so(self, missing: str) -> None:
        env = {k: v for k, v in FULL.items() if k != missing}
        config = RunsConfig.from_env(env)
        assert config.enabled is False
        assert config.error == config_module.CONFIG_INCOMPLETE

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            (config_module.ENV_AGENT, "Gwen"),
            (config_module.ENV_AGENT, "thor"),
            (config_module.ENV_HARNESS, "Open Code"),
            (config_module.ENV_REPOS, "/srv/\x07repo"),
            (config_module.ENV_REPOS, ","),
        ],
    )
    def test_a_bad_value_is_off_and_says_so(self, name: str, value: str) -> None:
        config = RunsConfig.from_env({**FULL, name: value})
        assert config.enabled is False
        assert config.error == config_module.CONFIG_INVALID


class FakeLane:
    """What the tools call on the lane, recorded."""

    def __init__(self) -> None:
        self.config = RunsConfig(agent_id=AGENT, harnesses=(HARNESS, "claude-code"), repos=(REPO,))
        self.calls: list[tuple[Any, ...]] = []
        self.noted: list[tuple[bool, bool]] = []
        self.turns: list[Any] = []
        self.decider = FakeDecider()
        self.gate = gate_for(self.decider)
        self.stoppable = True
        self.refusals: list[tuple[str, str]] = []
        run = SimpleNamespace(run_id="thor-gwen.run.0001", conversation_id="conv-1")
        self.book = SimpleNamespace(unfinished=lambda: [run])

    def can_stop(self, run_id: Optional[str], turn: TurnRef) -> bool:
        return self.stoppable

    def nothing_to_stop(self) -> str:
        return "run-refused-no-run"

    def guarded(self, tool: str, code: str) -> str:
        self.calls.append(("guarded", tool, code))
        return code

    def refused(self, code: str) -> str:
        self.calls.append(("refused", code))
        return code

    def note_tool(
        self, started: bool, sent: bool, refused: Optional[str] = None, turn: Any = None
    ) -> None:
        self.noted.append((started, sent))
        self.turns.append(turn)

    def begin_tool(self) -> None:
        self.begun = True

    def note_refusal(self, tool: str, code: str) -> None:
        self.refusals.append((tool, code))

    def submit(
        self, task: str, repo: str, harness: str, turn: TurnRef, budget: Optional[float] = None
    ) -> str:
        self.calls.append(("submit", task, repo, harness, turn.turn_id))
        self.budget = budget
        return "run-started x"

    def cancel(self, run_id: Optional[str], turn: TurnRef, budget: Optional[float] = None) -> str:
        self.calls.append(("cancel", run_id, turn.turn_id))
        return "run-cancel-sent x"


def _tools(words: Optional[str]) -> tuple[FakeLane, dict[str, Any]]:
    lane = FakeLane()
    turn = TurnRef("conv-1", "typed-3", words) if words is not None else None
    specs = tool_module.build_run_tools(lane, lambda: turn)
    return lane, {spec.name: spec for spec in specs}


class TestTheTools:
    def test_the_schemas_list_only_what_is_configured(self) -> None:
        _, specs = _tools("start a run")
        params = specs[START_RUN_TOOL_NAME].parameters
        assert params["required"] == ["task"]
        assert params["properties"]["repo"]["enum"] == [REPO]
        assert params["properties"]["harness"]["enum"] == [HARNESS, "claude-code"]
        assert specs[STOP_RUN_TOOL_NAME].parameters["required"] == []

    def test_a_start_on_the_operators_words_submits_with_the_defaults(self) -> None:
        lane, specs = _tools("start a run to fix the tests")
        assert specs[START_RUN_TOOL_NAME].fn(task="fix the tests") == "run-started x"
        assert lane.calls == [("submit", "fix the tests", REPO, HARNESS, "typed-3")]

    def test_a_listed_harness_may_be_chosen(self) -> None:
        lane, specs = _tools("start a run")
        specs[START_RUN_TOOL_NAME].fn(task="t", harness="claude-code")
        assert lane.calls[0][3] == "claude-code"

    @pytest.mark.parametrize(
        "arguments", [{"task": ""}, {"task": 7}, {"task": "x" * (tool_module.MAX_TASK_CHARS + 1)}]
    )
    def test_a_bad_task_sends_nothing(self, arguments: dict[str, Any]) -> None:
        lane, specs = _tools("start a run")
        assert specs[START_RUN_TOOL_NAME].fn(**arguments) == tool_module.REFUSE_BAD_TASK
        assert lane.calls == [("refused", tool_module.REFUSE_BAD_TASK)]

    @pytest.mark.parametrize("arguments", [{"repo": "/etc"}, {"harness": "shell"}, {"repo": 3}])
    def test_an_unlisted_choice_sends_nothing(self, arguments: dict[str, Any]) -> None:
        lane, specs = _tools("start a run")
        answer = specs[START_RUN_TOOL_NAME].fn(task="t", **arguments)
        assert answer == tool_module.REFUSE_BAD_CHOICE
        assert lane.calls == [("refused", tool_module.REFUSE_BAD_CHOICE)]

    def test_no_operator_turn_sends_nothing(self) -> None:
        lane, specs = _tools(None)
        answer = specs[START_RUN_TOOL_NAME].fn(task="fix the tests")
        assert answer == tool_module.REFUSE_NOT_OPERATOR
        assert lane.calls == [("guarded", START_RUN_TOOL_NAME, tool_module.REFUSE_NOT_OPERATOR)]

    def test_each_call_names_its_turn_to_the_lane(self) -> None:
        lane, specs = _tools("fix the tests")
        specs[START_RUN_TOOL_NAME].fn(task="fix the tests")
        assert lane.turns == [("conv-1", "typed-3")]

    def test_a_call_outside_an_operator_turn_names_no_turn(self) -> None:
        lane, specs = _tools(None)
        specs[START_RUN_TOOL_NAME].fn(task="fix the tests")
        assert lane.turns == [None]

    def test_a_start_the_decider_does_not_confirm_sends_nothing(self) -> None:
        lane, specs = _tools("what did the library say about deploys")
        lane.decider.refuse()
        answer = specs[START_RUN_TOOL_NAME].fn(task="deploy to production now")
        assert answer.startswith(gate_module.REFUSE_NOT_CONFIRMED)
        assert lane.calls == []

    def test_the_decider_reads_the_operators_words_and_the_task(self) -> None:
        lane, specs = _tools("start a run to fix the tests")
        specs[START_RUN_TOOL_NAME].fn(task="fix the tests")
        (body,) = lane.decider.requests
        assert body["state"] == gate_module.state_text(
            gate_module.Proposal(
                START_RUN_TOOL_NAME,
                "start a run to fix the tests",
                gate_module.describe(START_RUN_TOOL_NAME, "fix the tests"),
            )
        )

    def test_the_submit_keeps_its_two_seconds_whatever_the_decision_took(self) -> None:
        lane, specs = _tools("start a run")
        specs[START_RUN_TOOL_NAME].fn(task="t")
        assert lane.budget == pytest.approx(2.0)

    def test_a_bad_task_is_refused_before_the_decider_is_asked(self) -> None:
        lane, specs = _tools("start a run")
        specs[START_RUN_TOOL_NAME].fn(task="")
        assert lane.decider.requests == []

    def test_stop_on_the_operators_words_cancels(self) -> None:
        lane, specs = _tools("stop")
        assert specs[STOP_RUN_TOOL_NAME].fn() == "run-cancel-sent x"
        assert lane.calls == [("cancel", None, "typed-3")]

    def test_stop_names_a_run_when_given(self) -> None:
        lane, specs = _tools("stop that run")
        specs[STOP_RUN_TOOL_NAME].fn(run_id=" thor-gwen.run.0001 ")
        assert lane.calls == [("cancel", "thor-gwen.run.0001", "typed-3")]

    def test_a_stop_the_decider_does_not_confirm_sends_nothing(self) -> None:
        lane, specs = _tools("how is it going")
        lane.decider.refuse()
        assert specs[STOP_RUN_TOOL_NAME].fn().startswith(gate_module.REFUSE_NOT_CONFIRMED)
        assert lane.calls == []

    def test_with_no_run_to_stop_the_decider_is_not_asked(self) -> None:
        lane, specs = _tools("stop")
        lane.stoppable = False
        assert specs[STOP_RUN_TOOL_NAME].fn() == "run-refused-no-run"
        assert lane.decider.requests == []
        assert lane.calls == []  # nothing is sent
