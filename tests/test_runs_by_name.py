"""Naming a run and a question, after the live test of 2026-12-13 (A to D).

The model named a run ``run-<run id>``, built from the arrival's own id form, and the
answer was refused as "no such question is waiting" although one was. Now:

- A: the model is shown a run's id as one labelled token, ``(run_id: <id>)``, never the
  arrival's id form; a given run id or question id is resolved forgivingly but never by
  guessing between runs; a label is a choice (in Hebrew too), and the same word given as
  the answer and the choice is the choice.
- B: every refused run tool call is counted by code and recorded with the tool and code.
- C: after a refused run tool call, the reply is a fixed, honest sentence.
- D: while a question waits, the tool line says an answer is sent only by calling
  ``answer_run``, and names the waiting run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import arrival_fence as fence_module
from embodiment.runs import control as control_module
from embodiment.runs import gate as gate_module
from embodiment.runs import lane as lane_module
from embodiment.runs import replies as replies_module
from embodiment.runs import tool as tool_module
from tests.runs_fakes import run_id_of, start
from tests.test_runs_gate_review import CONVERSATION, Rig

ANSWER, STOP, STEER = (
    tool_module.ANSWER_RUN_TOOL_NAME,
    tool_module.STOP_RUN_TOOL_NAME,
    tool_module.STEER_RUN_TOOL_NAME,
)
RED, GREEN = "אדום", "ירוק"


@pytest.fixture()
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def _colour(rig: Rig) -> str:
    run_id = start(rig.lane, CONVERSATION)
    rig.core.ask(run_id, 1, "which colour?", RED, GREEN)
    return run_id


# ── A: what the model is shown ──────────────────────────────────────────────────────


class TestTheModelIsShownTheRunIdAsOneToken:
    ARRIVAL = {
        "arrival_id": "run:spark-tester.run.01M9QQ:4",
        "kind": "question",
        "level": "urgent",
        "source": "run",
        "run_id": "spark-tester.run.01M9QQ",
        "conversation_id": "c",
        "text": "which colour?",
        "at": 1.0,
    }

    def test_a_run_arrival_names_its_run_id_plainly(self) -> None:
        block = fence_module.fence_arrivals([self.ARRIVAL], "c")
        assert "(run_id: spark-tester.run.01M9QQ)" in block

    def test_the_arrivals_own_id_form_is_never_shown(self) -> None:
        block = fence_module.fence_arrivals([self.ARRIVAL], "c")
        assert "run-spark-tester" not in block
        assert "run:spark-tester" not in block

    def test_a_started_run_names_its_run_id(self, rig: Rig) -> None:
        result = rig.lane.submit("fix it", *_choices(rig), _turn())
        run_id = run_id_of(result)
        assert result.startswith(f"{lane_module.STARTED} (run_id: {run_id})")

    def test_a_sent_answer_names_its_run_id(self, rig: Rig) -> None:
        run_id = _colour(rig)
        rig.words = GREEN
        assert f"(run_id: {run_id})" in rig.call(ANSWER, choices=[GREEN])

    def test_the_which_run_refusal_names_each_run_id(self, rig: Rig) -> None:
        first, second = _colour(rig), _colour(rig)
        rig.words = GREEN
        result = rig.call(ANSWER, choices=[GREEN])
        assert f"(run_id: {first})" in result
        assert f"(run_id: {second})" in result


def _choices(rig: Rig) -> tuple[str, str]:
    config = rig.lane.config
    return config.repos[0], config.harnesses[0]


def _turn() -> Any:
    return tool_module.TurnRef(CONVERSATION, "typed-1", "start a run")


# ── A: what the tools accept ────────────────────────────────────────────────────────


class TestARunIdIsResolvedForgivinglyNeverByGuessing:
    def test_the_live_tests_exact_arguments_answer_the_question(self, rig: Rig) -> None:
        run_id = _colour(rig)
        rig.words = GREEN
        result = rig.call(
            ANSWER,
            run_id=f"run-{run_id}",
            question_id=None,
            answer=GREEN,
            choices=[GREEN],
            decision=None,
        )
        assert result.startswith(tool_module.ANSWER_SENT)
        (sent,) = rig.core.answers
        assert sent["choice_ids"] == ["c2"]
        assert "answer" not in sent  # the same word as the choice is the choice

    def test_the_arrival_id_form_names_the_run(self, rig: Rig) -> None:
        run_id = _colour(rig)
        rig.words = GREEN
        assert rig.call(ANSWER, run_id=f"run:{run_id}:4", choices=[GREEN]).startswith(
            tool_module.ANSWER_SENT
        )

    def test_two_runs_whose_ids_both_appear_are_refused(self, rig: Rig) -> None:
        first, second = _colour(rig), _colour(rig)
        rig.words = GREEN
        result = rig.call(ANSWER, run_id=f"{first} {second}", choices=[GREEN])
        assert result.startswith(tool_module.REFUSE_UNKNOWN_RUN)
        assert rig.core.answers == []

    def test_an_id_that_matches_nothing_names_the_waiting_run(self, rig: Rig) -> None:
        run_id = _colour(rig)
        rig.words = GREEN
        result = rig.call(ANSWER, run_id="run-nothing-like-it", choices=[GREEN])
        assert result.startswith(tool_module.REFUSE_UNKNOWN_RUN)
        assert f"(run_id: {run_id})" in result
        assert "no such question is waiting" not in result
        assert rig.core.answers == []
        assert rig.requests == []

    def test_a_question_id_is_resolved_the_same_way(self, rig: Rig) -> None:
        run_id = start(rig.lane, CONVERSATION)
        rig.core.ask(run_id, 1, "which colour?", RED, GREEN)
        second = rig.core.ask(run_id, 2, "which size?", "small", "large")
        rig.words = "large"
        result = rig.call(
            ANSWER, run_id=run_id, question_id=f"question {second}.", choices=["large"]
        )
        assert result.startswith(tool_module.ANSWER_SENT)
        assert rig.core.answers[0]["question_id"] == second

    def test_a_stop_resolves_the_run_id(self, rig: Rig) -> None:
        run_id = start(rig.lane, CONVERSATION)
        rig.words = "stop that run"
        assert rig.call(STOP, run_id=f"run-{run_id}").startswith(lane_module.CANCEL_SENT)
        assert rig.core.cancels[0]["run_id"] == run_id

    def test_a_stop_with_an_unknown_run_id_lists_the_runs(self, rig: Rig) -> None:
        run_id = start(rig.lane, CONVERSATION)
        rig.words = "stop that run"
        result = rig.call(STOP, run_id="run-unknown")
        assert result.startswith(tool_module.REFUSE_UNKNOWN_RUN)
        assert f"(run_id: {run_id})" in result
        assert rig.core.cancels == []

    def test_a_steer_resolves_the_run_id(self, rig: Rig) -> None:
        run_id = start(rig.lane, CONVERSATION)
        rig.words = "tell it to use the other branch"
        result = rig.call(STEER, message="use the other branch", run_id=f"run:{run_id}:2")
        assert result.startswith(tool_module.STEER_SENT)
        assert rig.core.steers[0]["run_id"] == run_id


class TestLabelsAreChoices:
    def test_a_hebrew_label_is_its_choice(self, rig: Rig) -> None:
        _colour(rig)
        rig.words = GREEN
        rig.call(ANSWER, choices=[GREEN])
        assert rig.core.answers[0]["choice_ids"] == ["c2"]

    def test_an_answer_that_is_a_label_is_that_choice(self, rig: Rig) -> None:
        _colour(rig)
        rig.words = GREEN
        assert rig.call(ANSWER, answer=GREEN).startswith(tool_module.ANSWER_SENT)
        assert rig.core.answers[0]["choice_ids"] == ["c2"]


# ── B: every refusal is counted and recorded ────────────────────────────────────────


class TestEveryRefusalIsVisible:
    def test_a_refusal_from_the_words_is_counted_by_code(self, rig: Rig) -> None:
        rig.words = GREEN
        rig.call(ANSWER, choices=[GREEN])  # nothing waits
        refusals = rig.lane.status()["tool_refusals"]
        assert refusals == {control_module.REFUSE_NO_QUESTION: 1}

    def test_each_refused_call_is_one_line_with_the_tool_and_the_code(self, rig: Rig) -> None:
        rig.words = GREEN
        rig.call(ANSWER, answer=GREEN)
        lines = [r for c, r in rig.lane.hooks.recorded if c == lane_module.DEGRADED_TOOL_REFUSED]
        assert lines == [f"{ANSWER}: {control_module.REFUSE_NO_QUESTION}"]

    def test_an_acting_call_is_no_refusal(self, rig: Rig) -> None:
        _colour(rig)
        rig.words = GREEN
        rig.call(ANSWER, choices=[GREEN])
        assert rig.lane.status()["tool_refusals"] == {}

    def test_a_gate_refusal_is_counted_too(self, rig: Rig) -> None:
        _colour(rig)
        rig.lane.decider.refuse()
        rig.words = "nice day"
        rig.call(ANSWER, choices=[GREEN])
        assert rig.lane.status()["tool_refusals"] == {gate_module.REFUSE_NOT_CONFIRMED: 1}


# ── C: the honest reply after a refusal ─────────────────────────────────────────────


class TestTheHonestReply:
    @pytest.mark.parametrize(
        ("code", "kind"),
        [
            (gate_module.REFUSE_NOT_CONFIRMED, replies_module.NOT_CONFIRMED),
            (gate_module.REFUSE_NO_DECIDER, replies_module.NOT_CONFIRMED),
            (tool_module.REFUSE_NOT_ASKED, replies_module.NOT_CONFIRMED),
            (tool_module.REFUSE_UNKNOWN_RUN, replies_module.WHICH),
            (control_module.REFUSE_WHICH_RUN, replies_module.WHICH),
            (control_module.REFUSE_NO_QUESTION, replies_module.WHICH),
            (lane_module.REFUSE_NO_RUN, replies_module.WHICH),
            (lane_module.REFUSE_UNAVAILABLE, replies_module.NO_ANSWER),
            (lane_module.REFUSE_CORE, replies_module.REFUSED_BY_CORE),
            (control_module.SENT_UNCONFIRMED, replies_module.SENT_NOT_CONFIRMED),
            (lane_module.REFUSE_TIMEOUT, replies_module.SENT_NOT_CONFIRMED),
            (control_module.REFUSE_BAD_ANSWER, replies_module.DID_NOT_FIT),
        ],
    )
    def test_each_code_has_its_class(self, code: str, kind: str) -> None:
        assert replies_module.kind_of(code) == kind

    @pytest.mark.parametrize("language", ["he", "en"])
    @pytest.mark.parametrize("kind", replies_module.KINDS)
    def test_each_class_has_a_sentence_in_both_languages(self, kind: str, language: str) -> None:
        assert replies_module.SENTENCES[language][kind]

    def test_an_acting_result_has_no_honest_reply(self) -> None:
        assert replies_module.kind_of(f"{tool_module.ANSWER_SENT} (run_id: x): sent") is None

    def test_the_lane_remembers_the_last_outcome_of_this_thread(self, rig: Rig) -> None:
        rig.words = GREEN
        rig.call(ANSWER, choices=[GREEN])
        assert rig.lane.last_tool_code() == control_module.REFUSE_NO_QUESTION


# ── D: the waiting question's line ──────────────────────────────────────────────────


class TestTheWaitingLine:
    @pytest.mark.parametrize("language", ["he", "en"])
    def test_it_names_the_run_and_says_only_the_tool_sends(self, language: str) -> None:
        line = replies_module.waiting_line(["spark-tester.run.01M9"], language)
        assert "(run_id: spark-tester.run.01M9)" in line
        assert tool_module.ANSWER_RUN_TOOL_NAME in line

    def test_no_waiting_question_is_no_line(self) -> None:
        assert replies_module.waiting_line([], "en") == ""

    def test_the_waiting_runs_are_this_conversations_unanswered_questions(self) -> None:
        arrivals = [
            {"kind": "question", "run_id": "r1", "conversation_id": "c"},
            {"kind": "question", "run_id": "r2", "conversation_id": "other"},
            {"kind": "done", "run_id": "r3", "conversation_id": "c"},
            {"kind": "question", "run_id": "r4", "conversation_id": "c"},
            {"kind": "question", "run_id": "r1", "conversation_id": "c"},
        ]
        waiting = replies_module.waiting_runs(
            arrivals, "c", unfinished={"r1", "r2", "r3"}, answered=lambda run_id: False
        )
        assert waiting == ["r1"]


def test_the_recorded_lines_carry_no_words(rig: Rig) -> None:
    rig.words = "the secret words"
    rig.call(ANSWER, answer="the secret answer")
    assert "secret" not in json.dumps(rig.lane.hooks.recorded)
