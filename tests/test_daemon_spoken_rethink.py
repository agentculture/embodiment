"""Follow-up to the spoken fillers and think tool (0.31.0 review): a think call after spoken
words, a silence after spoken words, the gate against the voice's return, and thinking kept
out of the voice-latency store."""

from __future__ import annotations

import time
from typing import Any

import pytest

from embodiment.daemon import spoken_fillers as sf
from embodiment.daemon.app.turns import _ChatTarget
from tests import _daemon_app_support as _support
from tests._spoken_fillers_support import (
    ANSWER,
    SPEECH,
    _app,
    _call,
    _content,
    _delay,
    _fast,
    _Gateway,
    _kinds,
    _pcm,
    _rows,
    _sse,
)

harness = _support.harness

RUSHED = "It arrives at ten forty."


def _rushed_then_think(answer_after_s: float) -> tuple[list[Any], Any]:
    steps = [
        _sse(*_content(f"{RUSHED} "), {"tool_calls": [_call(sf.THINK_TOOL)]}),
        _sse(*_content(ANSWER)),
    ]
    calls = {"n": 0}

    def slow_second() -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            time.sleep(answer_after_s)  # the thinking step

    return steps, slow_second


def _switches(**more: Any) -> dict[str, Any]:
    base = {"spoken_stream": True, "spoken_thinking_off": True, "spoken_think_tool": True}
    return {**base, **more}


def test_a_think_call_after_spoken_words_says_a_rethink_filler_between(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, **_switches(spoken_fillers=True))
    steps, slow_second = _rushed_then_think(0.5)
    gateway = _Gateway(monkeypatch, *steps)
    _delay(monkeypatch, gateway, slow_second)
    h.app.run_turn(SPEECH)
    rethink = sf.PHRASES["he"][sf.KIND_RETHINK][0]
    assert _kinds(h) == [sf.KIND_RETHINK]
    order = endpoint.played.index(_pcm(rethink))
    assert order == 1  # after the rushed sentence, before the thought answer
    row = _rows(h)[-1]
    assert row["words_before_think"] == 1
    assert rethink not in row["said"]
    assert RUSHED in row["said"]
    status = h.app.status()
    assert status["spoken_think_tool"]["think_after_words"] == 1
    assert status["spoken_fillers"]["said_by_kind"][sf.KIND_RETHINK] == 1


def test_a_rethink_filler_gives_way_to_a_thought_answer_already_ready() -> None:
    state = sf.TurnFillers(0.0, "he")
    state.real_at, state.think_at, state.offered_at = 1.0, 2.0, 3.0
    assert state.allowed(sf.KIND_RETHINK, 3.0) == sf.DROP_ANSWER_READY
    state.offered_at = 1.0
    assert state.allowed(sf.KIND_RETHINK, 3.0) is None


def test_with_fillers_off_words_before_the_think_call_are_still_counted(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, **_switches())
    steps, _ = _rushed_then_think(0.0)
    _Gateway(monkeypatch, *steps)
    h.app.run_turn(SPEECH)
    assert [p for p in sf.PHRASES["he"][sf.KIND_RETHINK] if _pcm(p) in endpoint.played] == []
    assert _rows(h)[-1]["words_before_think"] == 1
    assert h.app.status()["spoken_think_tool"]["think_after_words"] == 1


def test_a_silence_chosen_after_spoken_words_still_writes_the_row(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live train turn (2026-12-21): words spoken, then ``stay_silent``; no row."""
    h, _, _ = _app(harness, **_switches())
    steps = [
        _sse(*_content(f"{RUSHED} "), {"tool_calls": [_call(sf.THINK_TOOL)]}),
        _sse({"tool_calls": [_call("stay_silent", '{"reason": "already answered"}')]}),
    ]
    _Gateway(monkeypatch, *steps)
    h.app.run_turn(SPEECH)
    row = _rows(h)[-1]
    assert row["text"] == RUSHED
    assert row["silent_after_speech"] is True
    assert row["thought"] is True


def test_a_silence_with_nothing_spoken_still_writes_no_row(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _, _ = _app(harness, **_switches())
    _Gateway(monkeypatch, _sse({"tool_calls": [_call("stay_silent", '{"reason": "aside"}')]}))
    h.app.run_turn(SPEECH)
    assert _rows(h) == []


def test_a_filler_is_never_in_said_or_matched_as_already_said(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast(monkeypatch)
    h, endpoint, _ = _app(harness, spoken_fillers=True, spoken_stream=True)
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    _delay(monkeypatch, gateway, lambda: time.sleep(0.3))
    h.app.run_turn(SPEECH)
    row = _rows(h)[-1]
    assert _kinds(h) == [sf.KIND_SLOW]
    assert row["said"] == ANSWER
    assert row["spoken_differs"] is False
    assert row["text"] == ANSWER
    assert endpoint.played[0] == _pcm(sf.PHRASES["he"][sf.KIND_SLOW][0])


def test_a_sentence_that_was_not_queued_leaves_the_turn_unspoken(harness: Any) -> None:
    h, _, _ = _app(harness, spoken_fillers=True)
    turn = type("T", (), {})()
    turn.fillers = sf.TurnFillers(0.0, "he")
    with h.app._filler_gate(turn):
        pass
    assert turn.fillers.real_at is not None
    h.app._filler_settle(turn, False)  # its synthesis failed: nothing was said
    assert turn.fillers.real_at is None
    with h.app._filler_gate(turn):
        pass
    h.app._filler_settle(turn, True)
    h.app._filler_settle(turn, False)  # a later failure does not unsay the first
    assert turn.fillers.real_at is not None
    assert turn.fillers.voiced is True
    h.app._filler_settle(None, False)


def test_a_thinking_step_is_no_voice_latency_sample(harness: Any) -> None:
    h, _, _ = _app(harness)
    target = _ChatTarget(role="cortex", deadline=5.0)
    thinks = {"on": True}
    timed = h.app._timed_spoken(lambda m: "ok", target, None, lambda: thinks["on"])
    store = h.app._voice_latency
    before = store.snapshot()
    assert timed([]) == "ok"
    assert store.snapshot() == before
    thinks["on"] = False
    timed([])
    assert store.snapshot() != before


def _two_calls(first: str, second: str) -> dict[str, Any]:
    calls = [_call(first), {**_call(second), "index": 1, "id": "c2"}]
    return {"tool_calls": calls}


@pytest.mark.parametrize(
    "steps",
    [
        [_sse(_two_calls(sf.THINK_TOOL, "no_such_tool")), _sse(*_content(ANSWER))],
        [
            _sse({"tool_calls": [_call(sf.THINK_TOOL)]}),
            _sse({"tool_calls": [_call(sf.THINK_TOOL)]}),
            _sse(*_content(ANSWER)),
        ],
    ],
    ids=["with-another-tool", "twice"],
)
def test_odd_think_calls_still_end_in_a_row(
    harness: Any, monkeypatch: pytest.MonkeyPatch, steps: list[Any]
) -> None:
    h, _, _ = _app(harness, **_switches())
    _Gateway(monkeypatch, *steps)
    h.app.run_turn(SPEECH)
    row = _rows(h)[-1]
    assert row["text"] == ANSWER
    assert row["thought"] is True
