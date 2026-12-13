"""The honest reply reads the whole turn, not only its last run tool call (review of t18,
finding 3).

A turn that started a run and then had a second run call refused used to be answered "I
didn't send it" while the run ran. The lane now records per turn whether any run tool
acted; when one did, the reply names both outcomes. The record starts again with the next
turn.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment.runs import replies as replies_module
from embodiment.runs import tool as tool_module
from embodiment.runs.tool import TurnRef
from tests.test_runs_gate_review import CONVERSATION, Rig

START, ANSWER = tool_module.START_RUN_TOOL_NAME, tool_module.ANSWER_RUN_TOOL_NAME
LANGUAGES = ("he", "en")


class TurnRig(Rig):
    """The gate review's rig with a turn id that a test can move to the next turn."""

    def __init__(self, tmp_path: Path) -> None:
        self.turn_id = "typed-1"
        super().__init__(tmp_path)

    def _turn(self) -> Optional[TurnRef]:
        return TurnRef(CONVERSATION, self.turn_id, self.words or "")

    def counts(self) -> tuple[int, ...]:
        """The daemon's tool counts as ``honest_after`` reads them (``[5:]`` the runs')."""
        return (0, 0, 0, 0, 0, *self.lane.tool_counts())

    def start(self) -> str:
        config = self.lane.config
        return self.call(START, task="fix it", repo=config.repos[0], harness=config.harnesses[0])

    def refused(self) -> str:
        return self.call(ANSWER, choices=["green"])  # no question waits: refused

    def honest(self, before: tuple[int, ...], language: str) -> Any:
        return replies_module.honest_after(self.lane, before, self.counts(), language)


@pytest.fixture()
def rig(tmp_path: Path) -> TurnRig:
    return TurnRig(tmp_path)


def _refusal(rig: TurnRig, language: str) -> str:
    return replies_module.honest_reply(rig.lane.turn_outcome()[1], language)


def _mixed(rig: TurnRig, language: str) -> str:
    return replies_module.mixed_reply(
        (replies_module.ACTED_STARTED,), rig.lane.turn_outcome()[1], language
    )


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_start_then_a_refusal_does_not_deny_the_start(rig: TurnRig, language: str) -> None:
    before = rig.counts()
    assert rig.start().startswith(tool_module.STARTED_RESULT)
    assert replies_module.refusal_code(rig.refused()) is not None
    assert rig.honest(before, language) == _mixed(rig, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_refusal_then_a_start_does_not_deny_the_start(rig: TurnRig, language: str) -> None:
    before = rig.counts()
    rig.refused()
    rig.start()
    assert rig.honest(before, language) == _mixed(rig, language)


def test_the_mixed_reply_names_the_start(rig: TurnRig) -> None:
    before = rig.counts()
    rig.start()
    rig.refused()
    assert replies_module.ACTED[replies_module.ACTED_STARTED]["en"] in rig.honest(before, "en")


def test_the_mixed_reply_names_the_refusal(rig: TurnRig) -> None:
    before = rig.counts()
    rig.start()
    rig.refused()
    assert _refusal(rig, "en") in rig.honest(before, "en")


def test_a_refusal_alone_is_the_plain_sentence(rig: TurnRig) -> None:
    before = rig.counts()
    rig.refused()
    assert rig.honest(before, "en") == _refusal(rig, "en")


def test_a_start_alone_leaves_the_models_reply(rig: TurnRig) -> None:
    before = rig.counts()
    rig.start()
    assert rig.honest(before, "en") is None


def test_the_next_turn_starts_a_new_record(rig: TurnRig) -> None:
    rig.start()
    rig.turn_id = "typed-2"
    before = rig.counts()
    rig.refused()
    assert rig.honest(before, "en") == _refusal(rig, "en")


def test_the_turn_records_what_acted_and_its_last_refusal(rig: TurnRig) -> None:
    rig.start()
    rig.refused()
    acted, refused = rig.lane.turn_outcome()
    assert acted == (replies_module.ACTED_STARTED,)
    assert replies_module.kind_of(refused) is not None


def test_a_new_turns_first_call_clears_what_the_last_turn_did(rig: TurnRig) -> None:
    rig.start()
    rig.turn_id = "typed-2"
    rig.refused()
    assert rig.lane.turn_outcome()[0] == ()


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_sent_and_a_start_are_both_named(language: str) -> None:
    both = (replies_module.ACTED_STARTED, replies_module.ACTED_SENT)
    reply = replies_module.mixed_reply(both, "run-refused-no-question", language)
    for kind in both:
        assert replies_module.ACTED[kind][language] in reply
