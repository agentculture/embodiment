"""Steering and answering a run by the operator's words (D5 t16; c79, h62).

The tools run over a real lane and controls with the fake core. The point of most tests is
what the core was NOT sent: an answer is never guessed onto a question.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment.runs import control as control_module
from embodiment.runs import gate as gate_module
from embodiment.runs import tool as tool_module
from embodiment.runs.control import ALREADY_ANSWERED, RunControl
from embodiment.runs.tool import ANSWER_RUN_TOOL_NAME, STEER_RUN_TOOL_NAME, TurnRef
from embodiment.runs.words import ByWords
from tests.runs_fakes import FakeCore, build_lane, start

QUESTION = "Which colour?"
CONVERSATION = "conv-1"
WHICH_RUN = control_module.REFUSE_WHICH_RUN
SECRET_QUESTION_TEXT = "the question text the model must not be shown"


class Rig:
    """Lane, core and the turn's tools; ``words`` is the operator's words of the turn."""

    def __init__(self, tmp_path: Path) -> None:
        self.core = FakeCore()
        self.lane = build_lane(tmp_path, self.core)
        self.control = RunControl(self.lane, self.lane.arrivals)
        self.words: Optional[str] = "go"
        self.conversation = CONVERSATION
        specs = tool_module.build_run_tools(self.lane, self._turn, ByWords(self.control))
        self.tools = {spec.name: spec.fn for spec in specs}

    def _turn(self) -> Optional[TurnRef]:
        if self.words is None:
            return None
        return TurnRef(self.conversation, "typed-9", self.words)

    def run(self, conversation: str = CONVERSATION) -> str:
        return start(self.lane, conversation)

    def answer(self, **arguments: Any) -> str:
        return self.tools[ANSWER_RUN_TOOL_NAME](**arguments)

    def steer(self, **arguments: Any) -> str:
        return self.tools[STEER_RUN_TOOL_NAME](**arguments)


@pytest.fixture()
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


class TestOffered:
    def test_the_controls_add_steer_and_answer(self, rig: Rig) -> None:
        assert set(rig.tools) == set(tool_module.RUN_TOOL_NAMES)

    def test_without_the_controls_only_start_and_stop_are_offered(self, rig: Rig) -> None:
        specs = tool_module.build_run_tools(rig.lane, rig._turn)
        assert [s.name for s in specs] == [
            tool_module.START_RUN_TOOL_NAME,
            tool_module.STOP_RUN_TOOL_NAME,
        ]

    def test_the_answer_schema_has_no_required_argument(self, rig: Rig) -> None:
        specs = {
            s.name: s
            for s in tool_module.build_run_tools(rig.lane, rig._turn, ByWords(rig.control))
        }
        schema = specs[ANSWER_RUN_TOOL_NAME].parameters
        assert schema["required"] == []
        assert set(schema["properties"]) == {
            "run_id",
            "question_id",
            "answer",
            "choices",
            "decision",
        }
        assert schema["properties"]["decision"]["enum"] == ["approve", "deny"]

    def test_the_steer_schema_requires_the_message(self, rig: Rig) -> None:
        specs = {
            s.name: s
            for s in tool_module.build_run_tools(rig.lane, rig._turn, ByWords(rig.control))
        }
        assert specs[STEER_RUN_TOOL_NAME].parameters["required"] == ["message"]


class TestSteerByWords:
    def test_the_operators_steer_words_send_to_this_conversations_run(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.words = "tell the run to use the other branch"
        result = rig.steer(message="use the other branch")
        assert result.startswith(f"{tool_module.STEER_SENT} (run_id: {run_id})")
        (sent,) = rig.core.steers
        assert sent["run_token"] == rig.core.tokens[run_id]

    def test_a_steer_the_decider_does_not_confirm_sends_nothing(self, rig: Rig) -> None:
        rig.run()
        rig.words = "how is it going"
        rig.lane.decider.refuse()
        assert gate_module.REFUSE_NOT_CONFIRMED in rig.steer(message="use the other branch")
        assert rig.core.steers == []

    def test_the_decider_reads_the_words_and_the_instruction(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.words = "tell it to use the other branch"
        rig.steer(message="use the other branch")
        state = rig.lane.decider.requests[-1]["state"]
        assert '"tell it to use the other branch"' in state
        assert "use the other branch" in state.split(gate_module.ACTION_LABEL)[1]
        assert run_id not in state  # the latest run is named as such, not by its id

    def test_a_turn_that_is_not_the_operators_sends_nothing(self, rig: Rig) -> None:
        rig.run()
        rig.words = None
        assert tool_module.REFUSE_NOT_OPERATOR in rig.steer(message="x")
        assert rig.core.steers == []

    def test_a_named_run_is_steered_wherever_it_was_asked(self, rig: Rig) -> None:
        run_id = rig.run("conv-other")
        rig.words = "steer it"
        rig.steer(message="go left", run_id=run_id)
        assert rig.core.steers[0]["run_id"] == run_id

    def test_with_no_run_the_refusal_says_so(self, rig: Rig) -> None:
        rig.words = "steer it"
        assert rig.steer(message="go").startswith("run-refused-no-run")
        assert rig.lane.decider.requests == []


class TestAnswerByWords:
    def _wait(self, rig: Rig, conversation: str = CONVERSATION, *labels: str) -> tuple[str, str]:
        run_id = rig.run(conversation)
        return run_id, rig.core.ask(run_id, 1, SECRET_QUESTION_TEXT, *labels)

    def test_one_question_in_this_conversation_takes_the_answer(self, rig: Rig) -> None:
        run_id, question = self._wait(rig)
        rig.words = "teal"
        result = rig.answer(answer="teal")
        assert result.startswith(f"{tool_module.ANSWER_SENT} (run_id: {run_id})")
        (sent,) = rig.core.answers
        assert sent["question_id"] == question
        assert sent["answer"] == "teal"
        assert sent["run_token"] == rig.core.tokens[run_id]

    def test_the_result_never_shows_the_questions_text(self, rig: Rig) -> None:
        self._wait(rig)
        rig.words = "teal"
        assert SECRET_QUESTION_TEXT not in rig.answer(answer="teal")

    def test_two_questions_send_nothing_until_the_run_is_named(self, rig: Rig) -> None:
        first, _ = self._wait(rig)
        second = rig.run("conv-2")
        rig.core.ask(second, 1, QUESTION)
        rig.words = "teal"
        unnamed = rig.answer(answer="teal")
        assert unnamed.startswith(WHICH_RUN)
        assert first in unnamed
        assert second in unnamed
        assert rig.core.answers == []
        named = rig.answer(answer="teal", run_id=second)
        assert named.startswith(f"{tool_module.ANSWER_SENT} (run_id: {second})")
        assert [a["run_id"] for a in rig.core.answers] == [second]

    def test_two_questions_never_show_their_text_when_naming_the_runs(self, rig: Rig) -> None:
        self._wait(rig)
        other = rig.run("conv-2")
        rig.core.ask(other, 1, SECRET_QUESTION_TEXT)
        rig.words = "teal"
        assert SECRET_QUESTION_TEXT not in rig.answer(answer="teal")

    def test_one_question_from_another_conversation_needs_the_run_named(self, rig: Rig) -> None:
        run_id, _ = self._wait(rig, "conv-other")
        rig.words = "teal"
        assert rig.answer(answer="teal").startswith(WHICH_RUN)
        assert rig.core.answers == []
        assert rig.answer(answer="teal", run_id=run_id).startswith(tool_module.ANSWER_SENT)

    def test_two_questions_in_one_run_need_the_question_named(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.core.ask(run_id, 1, QUESTION)
        second = rig.core.ask(run_id, 2, QUESTION)
        rig.words = "teal"
        assert rig.answer(answer="teal", run_id=run_id).startswith(WHICH_RUN)
        assert rig.core.answers == []
        sent = rig.answer(answer="teal", run_id=run_id, question_id=second)
        assert sent.startswith(tool_module.ANSWER_SENT)
        assert rig.core.answers[0]["question_id"] == second

    def test_no_question_waiting_sends_nothing(self, rig: Rig) -> None:
        rig.run()
        rig.words = "teal"
        assert rig.answer(answer="teal").startswith("run-refused-no-question")
        assert rig.core.answers == []

    def test_choices_are_named_by_label_and_sent_as_ids(self, rig: Rig) -> None:
        self._wait(rig, CONVERSATION, "Red", "Blue")
        rig.words = "the blue one"
        assert rig.answer(choices=["blue"]).startswith(tool_module.ANSWER_SENT)
        assert rig.core.answers[0]["choice_ids"] == ["c2"]

    def test_a_label_that_matches_nothing_sends_nothing_and_lists_the_choice_ids(
        self, rig: Rig
    ) -> None:
        self._wait(rig, CONVERSATION, "Red", "Blue")
        rig.words = "green"
        result = rig.answer(choices=["green"])
        assert result.startswith("run-refused-bad-answer")
        assert "c1, c2" in result  # the ids, never the run's labels
        assert rig.core.answers == []

    def test_a_second_answer_is_reported_as_answered(self, rig: Rig) -> None:
        self._wait(rig)
        rig.words = "teal"
        rig.answer(answer="teal")
        run_id = rig.lane.book.unfinished()[0].run_id
        again = rig.answer(answer="pink", run_id=run_id)
        assert again.startswith(ALREADY_ANSWERED)
        assert len(rig.core.answers) == 1

    def test_words_the_decider_does_not_take_as_an_answer_answer_nothing(self, rig: Rig) -> None:
        self._wait(rig)
        rig.words = "what colour should it be?"
        rig.lane.decider.refuse()
        assert gate_module.REFUSE_NOT_CONFIRMED in rig.answer(answer="teal")
        assert rig.core.answers == []

    def test_the_decider_reads_the_question_as_data_with_the_words(self, rig: Rig) -> None:
        self._wait(rig)
        rig.words = "teal"
        rig.answer(answer="teal")
        body = rig.lane.decider.requests[-1]
        assert SECRET_QUESTION_TEXT in body["state"]
        asked = body["questions"]["asked"]["instructions"]
        assert asked.startswith(gate_module.QUESTION_ANSWERS)

    def test_with_more_than_one_waiting_the_decider_is_not_asked(self, rig: Rig) -> None:
        self._wait(rig)
        self._wait(rig)
        rig.words = "teal"
        assert rig.answer(answer="teal").startswith(WHICH_RUN)
        assert rig.lane.decider.requests == []

    def test_a_turn_that_is_not_the_operators_answers_nothing(self, rig: Rig) -> None:
        self._wait(rig)
        rig.words = None
        assert tool_module.REFUSE_NOT_OPERATOR in rig.answer(answer="teal")
        assert rig.core.answers == []


class TestApprovals:
    def _approval(self, rig: Rig) -> str:
        run_id = rig.run()
        rig.core.ask(run_id, 1, "Run the deploy?", kind="approval", free_text=False)
        return run_id

    @pytest.mark.parametrize(
        ("words", "decision"),
        [("yes go ahead", "approve"), ("no do not", "deny"), ("כן", "approve"), ("לא", "deny")],
    )
    def test_the_decision_the_words_say_is_sent(self, rig: Rig, words: str, decision: str) -> None:
        self._approval(rig)
        rig.words = words
        assert rig.answer(decision=decision).startswith(tool_module.ANSWER_SENT)
        assert rig.core.answers[0]["decision"] == decision

    def test_a_decision_the_decider_does_not_match_is_not_sent(self, rig: Rig) -> None:
        self._approval(rig)
        rig.words = "no do not"
        rig.lane.decider.matches = 0.1
        assert gate_module.REFUSE_NOT_CONFIRMED in rig.answer(decision="approve")
        assert rig.core.answers == []
        assert "approve" in rig.lane.decider.requests[-1]["state"]


class TestTheConfirmationCounters:
    def test_a_started_run_counts_as_started(self, rig: Rig) -> None:
        rig.words = "start a run to fix it"
        rig.tools[tool_module.START_RUN_TOOL_NAME](task="fix it")
        assert rig.lane.tool_counts() == (1, 1, 0)

    def test_a_refusal_counts_as_a_call_and_nothing_more(self, rig: Rig) -> None:
        rig.words = "how are you"
        rig.lane.decider.refuse()
        rig.tools[tool_module.START_RUN_TOOL_NAME](task="fix it")
        assert rig.lane.tool_counts() == (1, 0, 0)

    def test_a_sent_answer_counts_as_sent(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.core.ask(run_id, 1, QUESTION)
        rig.words = "teal"
        rig.answer(answer="teal")
        assert rig.lane.tool_counts() == (1, 0, 1)

    def test_the_result_words_match_the_lanes_own(self) -> None:
        from embodiment.runs import lane as lane_module

        assert tool_module.STARTED_RESULT == lane_module.STARTED
        assert tool_module.SENT_RESULTS[0] == lane_module.CANCEL_SENT
