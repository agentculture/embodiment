"""The operator-words gate for the run tools (D5 t15 review, S2 and S1).

The gate decides WHETHER a run may be started, stopped or steered: only when the
operator's own words in this turn address that request to Gwen. It counts an imperative
or a request form ("can you", "please", "I want you to") whose verb is the first word of
its sentence and whose object is a run, a task, a job, "it" or "that", or, for a start,
a description of the work. A noun ("the run"), a past or third-person form, a question
(a question mark, or a sentence that opens with an interrogative or an auxiliary) and a
negated sentence never count. Too strict is cheaper than too loose: a refused real request
costs the operator one more sentence.
"""

from __future__ import annotations

import pytest

from embodiment.runs import gate
from embodiment.runs.tool import START_RUN_TOOL_NAME, STEER_RUN_TOOL_NAME, STOP_RUN_TOOL_NAME

START, STOP, STEER = START_RUN_TOOL_NAME, STOP_RUN_TOOL_NAME, STEER_RUN_TOOL_NAME

#: (tool, words, counts) - every sentence the review named, and the ones that must stay.
TABLE = [
    # the review's starts that must NOT count
    (START, "I went for a run this morning", False),
    (START, "the run finished, thanks", False),
    (START, "tell me about the last run", False),
    (START, "the run started an hour ago", False),
    (START, "I'll start cooking now", False),
    (START, "No need to start a run", False),
    (START, "I don't want to run it yet", False),
    (START, "Do not, ever, run it", False),
    (START, "did the run finish", False),
    (START, "הריצה הסתיימה", False),
    (START, "הוא כבר התחיל", False),
    (START, "מתי זה התחיל", False),
    (START, "להפעיל את האור בסלון", False),
    (START, "לא צריך להריץ", False),
    # the review's stops that must NOT count
    (STOP, "Please don't ever stop it", False),
    (STOP, "I don't want you to stop it", False),
    (STOP, "Do not, under any circumstances, stop it", False),
    (STOP, "I can't stop laughing", False),
    (STOP, "the bus stop is near", False),
    (STOP, "stop talking", False),
    (STOP, "did you stop the run", False),
    (STOP, "זה די טוב", False),
    # refused before the review, and still refused
    (START, "Did the run finish?", False),
    (START, "don't run anything", False),
    (START, "אל תריצי כלום", False),
    (START, "What is a run? Do not start anything, just explain", False),
    (STOP, "don't stop it", False),
    (STOP, "never cancel it", False),
    (STOP, "אל תעצרי", False),
    (STOP, "אני לא רוצה שתעצרי", False),
    (STOP, "Did the run finish? ... do not stop anything", False),
    # the live test's requests, which must still count
    (
        START,
        "Gwen, start a run in the repository: create a file named hello.txt containing "
        "the words hi from Gwen",
        True,
    ),
    (START, "Gwen, start a run: run the shell command sleep 200 and then reply done.", True),
    (STOP, "Gwen, stop that run.", True),
    (
        START,
        "Gwen, start a run that first asks me which colour to use, with the options red "
        "and green",
        True,
    ),
    # natural variants that must count
    (START, "please kick off a run to fix the failing test", True),
    (START, "can you run the tests in the repo for me", True),
    (START, "start a run to fix the failing tests", True),
    (START, "Run the migration on the demo repo", True),
    (START, "kick off an agent to look into the flaky test", True),
    (START, "I want you to start a run that updates the readme", True),
    (START, "תתחילי ריצה שבודקת את הבדיקות", True),
    (START, "תריצי את הבדיקות בריפו", True),
    (START, "תפעילי סוכן שיתקן את הבאג", True),
    (START, "גוון, תריצי סוכן שיתקן את הבדיקות", True),
    (STOP, "cancel it", True),
    (STOP, "stop", True),
    (STOP, "cancel that run", True),
    (STOP, "תעצרי את הריצה", True),
    (STOP, "עצרי", True),
    (STOP, "תבטלי את זה", True),
    # steer: the same care
    (STEER, "tell the run to use the other branch", True),
    (STEER, "steer it towards the smaller fix", True),
    (STEER, "let the agent know the tests live in tests/unit", True),
    (STEER, "תגידי לריצה להשתמש בענף השני", True),
    (STEER, "focus on the tests", False),
    (STEER, "did you tell the run?", False),
    (STEER, "don't tell the run anything", False),
    (STEER, "I told the run already", False),
    (STEER, "how is it going", False),
]


@pytest.mark.parametrize(("tool", "words", "counts"), TABLE)
def test_the_gate(tool: str, words: str, counts: bool) -> None:
    assert gate.operator_asks(tool, words) is counts


def test_the_table_holds_what_the_review_named() -> None:
    """The counts the report quotes: refused and allowed, per tool."""
    refused = sum(1 for _, _, counts in TABLE if not counts)
    allowed = sum(1 for _, _, counts in TABLE if counts)
    assert (refused, allowed) == (36, 24)


@pytest.mark.parametrize("words", [None, 7, "", "   "])
def test_words_that_are_no_text_never_count(words: object) -> None:
    assert gate.operator_asks(START, words) is False


def test_an_unknown_tool_never_counts() -> None:
    assert gate.operator_asks("answer_run", "start a run") is False
