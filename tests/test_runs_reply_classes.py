"""No fixed reply claims an action that did not happen (review of t18, finding 2).

The honest reply after a refused run tool call is a fixed sentence per class. Each code the
gate, the tool, the lane and the control can return is classified here by hand, with what
really happened, and checked against the class the replies module gives it: a code for which
nothing was sent never gets a sentence that says it was sent, and a code that was sent
never gets one that says it was not. A new code fails this test until it is classified.
"""

from __future__ import annotations

from types import ModuleType

import pytest

from embodiment.runs import control as control_module
from embodiment.runs import gate as gate_module
from embodiment.runs import lane as lane_module
from embodiment.runs import replies as replies_module
from embodiment.runs import tool as tool_module

R = replies_module
_MODULES: tuple[ModuleType, ...] = (gate_module, tool_module, lane_module, control_module)

#: Every refusal code, by hand: (its class, whether the request reached the core).
EXPECTED = {
    gate_module.REFUSE_NOT_CONFIRMED: (R.NOT_CONFIRMED, False),
    gate_module.REFUSE_NO_DECIDER: (R.NOT_CONFIRMED, False),
    gate_module.REFUSE_TOO_LONG: (R.TOO_LONG, False),
    tool_module.REFUSE_NOT_OPERATOR: (R.NOT_CONFIRMED, False),
    tool_module.REFUSE_NOT_ASKED: (R.NOT_CONFIRMED, False),
    tool_module.REFUSE_UNKNOWN_RUN: (R.WHICH, False),
    tool_module.REFUSE_BAD_TASK: (R.DID_NOT_FIT, False),
    tool_module.REFUSE_BAD_CHOICE: (R.DID_NOT_FIT, False),
    lane_module.REFUSE_NO_RUN: (R.WHICH, False),
    lane_module.REFUSE_UNAVAILABLE: (R.NO_ANSWER, False),
    lane_module.REFUSE_BOOK: (R.RUN_BOOK, False),
    lane_module.REFUSE_CORE: (R.REFUSED_BY_CORE, True),
    # the lane's own timeouts: a submit or a stop that was sent and not confirmed
    lane_module.REFUSE_TIMEOUT: (R.SENT_NOT_CONFIRMED, True),
    lane_module.REFUSE_UNCONFIRMED: (R.SENT_NOT_CONFIRMED, True),
    control_module.SENT_UNCONFIRMED: (R.SENT_NOT_CONFIRMED, True),
    # the control's read before a send timed out: nothing was sent
    control_module.REFUSE_READ_TIMEOUT: (R.NO_ANSWER, False),
    control_module.REFUSE_FINISHED: (R.WHICH, False),
    control_module.REFUSE_NO_TOKEN: (R.RUN_BOOK, False),
    control_module.REFUSE_BAD_MESSAGE: (R.DID_NOT_FIT, False),
    control_module.REFUSE_BAD_ANSWER: (R.DID_NOT_FIT, False),
    control_module.REFUSE_NO_QUESTION: (R.WHICH, False),
    control_module.REFUSE_WHICH_RUN: (R.WHICH, False),
    control_module.REFUSE_FAULT: (R.FAILED_HERE, False),
}

#: The classes whose sentence says the request reached the core.
REACHED = (R.SENT_NOT_CONFIRMED, R.REFUSED_BY_CORE)


def _declared_codes() -> set[str]:
    found = set()
    for module in _MODULES:
        for name, value in vars(module).items():
            if name.isupper() and isinstance(value, str) and R.refusal_code(value) == value:
                found.add(value)
    return found


def test_every_declared_refusal_code_is_classified_here() -> None:
    assert _declared_codes() == set(EXPECTED)


@pytest.mark.parametrize("code", sorted(EXPECTED))
def test_each_code_has_its_class(code: str) -> None:
    assert R.kind_of(code) == EXPECTED[code][0]


@pytest.mark.parametrize("code", sorted(EXPECTED))
def test_no_reply_claims_a_send_that_did_not_happen(code: str) -> None:
    reached = EXPECTED[code][1]
    assert (R.kind_of(code) in REACHED) is reached


@pytest.mark.parametrize("code", sorted(EXPECTED))
def test_each_code_is_classified_explicitly(code: str) -> None:
    """No code falls to the default class by accident."""
    assert code in R.CLASSIFIED


@pytest.mark.parametrize("language", ["he", "en"])
@pytest.mark.parametrize("kind", R.KINDS)
def test_each_class_has_a_sentence_in_both_languages(kind: str, language: str) -> None:
    assert R.SENTENCES[language][kind]


def test_only_the_sent_classes_say_it_was_sent_in_english() -> None:
    saying_sent = {k for k, text in R.SENTENCES["en"].items() if text.startswith("I sent")}
    assert saying_sent == {R.SENT_NOT_CONFIRMED}


def test_the_refused_by_core_sentence_names_a_refusal() -> None:
    assert "refused" in R.SENTENCES["en"][R.REFUSED_BY_CORE]


def test_the_run_book_sentence_names_the_run_book() -> None:
    assert "run book" in R.SENTENCES["en"][R.RUN_BOOK]


class _Call:
    """A core call that timed out before it was answered."""

    timed_out = True
    error = None
    fault = False


def test_a_read_that_timed_out_is_the_read_timeout_code() -> None:
    assert control_module._failed(_Call())["code"] == control_module.REFUSE_READ_TIMEOUT


def test_a_send_that_timed_out_is_sent_unconfirmed() -> None:
    assert control_module._failed(_Call(), sent=True)["code"] == control_module.SENT_UNCONFIRMED


def test_the_read_timeout_has_a_hint_that_nothing_was_sent() -> None:
    assert "nothing was sent" in control_module.HINTS[control_module.REFUSE_READ_TIMEOUT]


def test_the_failed_here_sentence_does_not_blame_the_control_plane() -> None:
    assert "control plane" not in R.SENTENCES["en"][R.FAILED_HERE]
