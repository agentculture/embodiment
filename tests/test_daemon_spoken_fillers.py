"""The daemon's half of ``EMBODIMENT_SPOKEN_FILLERS``: when a filler is said, and when not."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import arrival_turns as at
from embodiment.daemon import spoken_fillers as sf
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests import _daemon_arrival_turns_support as arrivals_support
from tests._spoken_fillers_support import (
    _ALL,
    ANSWER,
    FIRST,
    HE,
    SECOND,
    SPEECH,
    _app,
    _call,
    _chat_bodies,
    _content,
    _delay,
    _fast,
    _fillers,
    _Gateway,
    _kinds,
    _pcm,
    _played_fillers,
    _rows,
    _said,
    _sse,
    _tool_then_answer,
)

harness = _support.harness


# ── off by default: nothing on the wire, no tool, no field ────────────────────


def test_both_switches_are_off_by_default_in_status(harness: Any) -> None:
    h, _, _ = _app(harness)
    status = h.app.status()
    assert status["spoken_fillers"]["enabled"] is False
    assert status["spoken_fillers"]["default"] == "off"
    assert status["spoken_fillers"]["switch"] == "EMBODIMENT_SPOKEN_FILLERS"
    assert status["spoken_think_tool"]["enabled"] is False
    assert status["spoken_think_tool"]["effective"] is False
    assert status["spoken_think_tool"]["tool"] == "think_it_through"


@pytest.mark.parametrize(
    "switches",
    [
        {"spoken_fillers": True},
        {"spoken_think_tool": True},  # thinking is not off: the tool has nothing to turn on
        {"spoken_thinking_off": True, "spoken_think_tool": False},
    ],
)
def test_the_request_bodies_are_what_they_were_without_the_think_tool(
    harness: Any, monkeypatch: pytest.MonkeyPatch, switches: dict[str, Any]
) -> None:
    base, _, _ = _app(harness)
    reference = _Gateway(monkeypatch, *_tool_then_answer())
    base.app.run_turn(SPEECH)
    h, _, _ = _app(harness, **switches)
    gateway = _Gateway(monkeypatch, *_tool_then_answer())
    h.app.run_turn(SPEECH)
    bodies, before = _chat_bodies(gateway), _chat_bodies(reference)
    if switches.get("spoken_thinking_off"):
        for body in before:
            body["chat_template_kwargs"] = {"enable_thinking": False}
    assert json.dumps(bodies, sort_keys=True) == json.dumps(before, sort_keys=True)
    names = [t["function"]["name"] for t in bodies[0].get("tools", [])]
    assert sf.THINK_TOOL not in names


def test_switches_off_no_filler_is_played_and_the_row_has_no_field(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness)
    _Gateway(monkeypatch, *_tool_then_answer())
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint) == []
    assert "fillers" not in _rows(h)[-1]


# ── the tool round ────────────────────────────────────────────────────────────


def test_a_tool_round_says_a_filler_before_the_answer(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, synth = _app(harness, spoken_fillers=True)
    _Gateway(monkeypatch, *_tool_then_answer())
    result = h.app.run_turn(SPEECH)
    filler = HE[sf.KIND_TOOL][0]
    assert endpoint.played[0] == _pcm(filler)  # first, before the answer
    assert len(endpoint.played) == 3  # then the answer: its sentence's two pieces and SECOND
    assert filler not in synth.calls  # played from the kept audio
    assert _fillers(h) == [{"kind": "tool", "text": filler, "at_ms": _fillers(h)[0]["at_ms"]}]
    # Not the reply: not in its text, its row's text or the page's reply events.
    assert filler not in result.spoken
    assert filler not in _rows(h)[-1]["text"]
    assert filler not in " ".join(_said(h))
    assert h.app.status()["spoken_fillers"]["said_by_kind"]["tool"] == 1


def test_stay_silent_is_not_a_tool_round(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    _Gateway(monkeypatch, _sse({"tool_calls": [_call("stay_silent")]}), _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint) == []


def test_a_spoken_preamble_means_no_tool_filler(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, spoken_fillers=True, spoken_stream=True)
    preamble = _sse(*_content("Let me look that up. "), {"tool_calls": [_call("no_such_tool")]})
    _Gateway(monkeypatch, preamble, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint) == []
    assert _said(h)[0] == "Let me look that up."
    status = h.app.status()["spoken_fillers"]
    assert status["dropped_by_reason"][sf.DROP_ANSWER_READY] == 1
    assert status["dropped"] == 1
    assert _fillers(h) == []


def test_a_typed_turn_never_gets_a_filler(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real typed turn, slow and with a tool round (both would say a filler on a spoken
    turn, as the same rig's spoken turn after it shows): no filler is said or even tried."""
    _fast(monkeypatch)
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    gateway = _Gateway(monkeypatch, *_tool_then_answer())
    _delay(monkeypatch, gateway, lambda: time.sleep(0.3))
    answer = h.app.controls().chat("typed question", None, None)
    assert answer["reply"] == ANSWER
    assert len(_chat_bodies(gateway)) == 2  # the tool round ran
    status = h.app.status()["spoken_fillers"]
    assert sum(status["said_by_kind"].values()) == 0
    assert status["dropped"] == 0
    assert _played_fillers(endpoint) == []
    assert "fillers" not in _rows(h)[-1]
    gateway = _Gateway(monkeypatch, *_tool_then_answer())
    _delay(monkeypatch, gateway, lambda: time.sleep(0.3))
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint)  # the rig says one on a spoken turn


def test_a_filler_is_not_in_the_next_turns_context(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _, _ = _app(harness, spoken_fillers=True)
    gateway = _Gateway(monkeypatch, *_tool_then_answer(), _sse(*_content(SECOND)))
    h.app.run_turn(SPEECH)
    assert _fillers(h)
    h.app.run_turn("ועוד שאלה")
    last = json.dumps(_chat_bodies(gateway)[-1]["messages"], ensure_ascii=False)
    assert FIRST in last  # the earlier reply is in the window
    assert not [p for p in _ALL if p in last]


def test_a_filler_whose_audio_is_not_kept_is_dropped(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    h.app._voice._phrases.clear()
    monkeypatch.setattr(h.app, "_fillers_warm", lambda language: None)
    _Gateway(monkeypatch, *_tool_then_answer())
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint) == []
    assert h.app.status()["spoken_fillers"]["dropped_by_reason"][sf.DROP_NOT_READY] == 1


def test_the_phrases_are_warmed_once_per_voice(harness: Any) -> None:
    h, _, synth = _app(harness, spoken_fillers=True)
    h.app._voice._phrases.clear()
    h.app._fillers_warm("en")
    h.app._fillers_warm("en")
    english = {p for k in sf.PHRASES["en"].values() for p in k}
    deadline = time.monotonic() + 5
    while len(h.app._voice._phrases) < len(english) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted(synth.calls) == sorted(english)  # each once, though two kinds share one


# ── the timed fillers ─────────────────────────────────────────────────────────


def test_a_slow_start_says_one_filler_then_still_on_it_up_to_the_cap(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast(monkeypatch, still=0.1)
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    _delay(monkeypatch, gateway, lambda: time.sleep(0.8))
    h.app.run_turn(SPEECH)
    assert _kinds(h) == ["slow", "still", "still"]  # MAX_STILL
    texts = [f["text"] for f in _fillers(h)]
    assert texts[1] != texts[2]
    assert [endpoint.played.index(_pcm(t)) for t in texts] == [0, 1, 2]
    assert h.app.status()["spoken_fillers"]["said_by_kind"] == {
        "tool": 0,
        "slow": 1,
        "still": 2,
        "think": 0,
        "rethink": 0,
    }


def test_no_slow_filler_when_the_answer_is_ready_in_time(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sf, "SLOW_START_S", 0.5)
    h, endpoint, _ = _app(harness, spoken_fillers=True, spoken_stream=True)
    lines = _sse(*_content(FIRST, " Take", " the early one."))
    lines.insert(2, lambda: time.sleep(0.8))  # the first sentence is ready, the rest is slow
    _Gateway(monkeypatch, lines)
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint) == []


def test_a_barge_in_stops_a_filler_and_the_ones_after_it(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast(monkeypatch, still=0.1)
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    slow = HE[sf.KIND_SLOW][0]
    long = _pcm(slow) + b"\x00\x01" * 24000  # a second of audio: still sounding at the onset
    h.app._voice._phrases[slow] = long

    def barge_in_after_the_filler() -> None:
        deadline = time.monotonic() + 5
        while long not in endpoint.played and time.monotonic() < deadline:
            time.sleep(0.005)
        h.app._on_event(wire.SpeechStarted(item_id="i2"))
        time.sleep(0.5)  # long enough for two "still on it" fillers, were any allowed

    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    _delay(monkeypatch, gateway, barge_in_after_the_filler)
    h.app.run_turn(SPEECH)
    assert endpoint.stopped_playback >= 1
    assert endpoint.played == [long]  # nothing after it, not even the answer
    assert _kinds(h) == ["slow"]
    assert h.app.status()["spoken_fillers"]["dropped_by_reason"][sf.DROP_SUPERSEDED] == 1


def test_a_daemon_started_turn_never_gets_a_filler(
    harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real daemon-started turn (an arrival), slow and with a tool round: no filler is
    said or tried; the same daemon's spoken turn after it says one."""
    _fast(monkeypatch)

    def slow_tool(_messages: Any) -> ModelResponse:
        time.sleep(0.3)
        return ModelResponse(content="", tool_calls=[ToolCall(id="c1", name="no_such_tool")])

    w = arrivals_support._world(harness, tmp_path)
    w.live()
    w.app._config = replace(
        w.app._config, spoken_fillers=True, spoken_think_tool=True, spoken_thinking_off=True
    )
    for phrase in _ALL:
        assert w.app._voice.keep_phrase(phrase)
    w.script.steps.extend([slow_tool, ModelResponse(content=arrivals_support.SAID)])
    w.arrive()
    before = len(w.script.calls)
    assert w.tick() == at.REPLIED
    assert len(w.script.calls) == before + 2  # the tool round ran
    assert sf.THINK_TOOL not in w.script.tools(before)
    status = w.app.status()["spoken_fillers"]
    assert sum(status["said_by_kind"].values()) == 0
    assert status["dropped"] == 0
    w.script.steps.extend([slow_tool, ModelResponse(content=arrivals_support.SAID)])
    w.app.run_turn(SPEECH)
    assert sum(w.app.status()["spoken_fillers"]["said_by_kind"].values()) >= 1
