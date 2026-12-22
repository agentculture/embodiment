"""The review of 0.31.0 (PR 144), findings 1 to 6 and 8 to 10: a filler never waits, never
blocks the turn, never lands after the answer is ready, is noted on a silent turn without
entering the window, is warmed without competing with an answer, and cannot fail a turn."""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import barge_decider as barge_module
from embodiment.daemon import spoken_fillers as sf
from embodiment.daemon.app.turns import _VoiceTurn
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import FakeEndpoint
from tests._spoken_fillers_support import (
    _ALL,
    ANSWER,
    SPEECH,
    _app,
    _call,
    _chat_bodies,
    _content,
    _delay,
    _fast,
    _Gateway,
    _join_warm,
    _kinds,
    _played_fillers,
    _rows,
    _sse,
    _tool_then_answer,
)

harness = _support.harness

PREAMBLE = "Let me look that up."


def _stamped(monkeypatch: pytest.MonkeyPatch, gateway: _Gateway) -> list[float]:
    """When each chat call reached the gateway (the tool ran between two of them)."""
    stamps: list[float] = []

    def urlopen(request: Any, timeout: float = 0) -> Any:
        if json.loads(request.data).get("messages"):
            stamps.append(time.monotonic())
        return gateway.urlopen(request, timeout)

    monkeypatch.setattr(app_module.urllib.request, "urlopen", urlopen)
    return stamps


def _dropped(h: Any, reason: str) -> int:
    return h.app.status()["spoken_fillers"]["dropped_by_reason"][reason]


def _said_count(h: Any) -> int:
    return sum(h.app.status()["spoken_fillers"]["said_by_kind"].values())


# ── finding 1: a filler never waits for the floor ─────────────────────────────


def test_a_held_floor_drops_the_tool_filler_and_the_tool_runs_at_once(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(barge_module, "FLOOR_WAIT_S", 1.0)
    h, endpoint, _ = _app(harness, spoken_fillers=True, barge_decider=True)
    stamps = _stamped(monkeypatch, _Gateway(monkeypatch, *_tool_then_answer()))
    h.app._barge_floor.clear()  # a sustained segment holds the floor
    h.app.run_turn(SPEECH)
    assert stamps[1] - stamps[0] < 0.5  # it waited 1.0 s before the fix
    assert _played_fillers(endpoint) == []
    assert _dropped(h, sf.DROP_FLOOR_HELD) == 1


# ── finding 2: a filler never blocks on the turn's gate ───────────────────────


def test_a_preamble_being_synthesized_does_not_hold_up_the_tool(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _, _ = _app(harness, spoken_fillers=True, spoken_stream=True)
    voice = h.app._voice
    inner = voice._synthesize

    def slow(text: str, config: Any) -> bytes:
        if PREAMBLE in text:
            time.sleep(1.0)
        return inner(text, config)

    voice._synthesize = slow
    preamble = _sse(*_content(f"{PREAMBLE} "), {"tool_calls": [_call("no_such_tool")]})
    stamps = _stamped(monkeypatch, _Gateway(monkeypatch, preamble, _sse(*_content(ANSWER))))
    h.app.run_turn(SPEECH)
    assert stamps[1] - stamps[0] < 0.5  # it waited for the preamble's synthesis before
    assert _dropped(h, sf.DROP_ANSWER_READY) == 1


def _here_turn(h: Any) -> tuple[_VoiceTurn, sf.TurnFillers]:
    turn = _VoiceTurn(serial=10_000, thread=threading.get_ident(), query="q", window=[], clock="")
    turn.fillers = sf.TurnFillers(h.app._clock(), "he")
    h.app._voice_turn = turn
    return turn, turn.fillers


def test_a_held_gate_drops_a_filler_without_waiting(harness: Any) -> None:
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    turn, state = _here_turn(h)
    state.gate.acquire()  # an answer sentence is being handed to the voice
    try:
        start = time.monotonic()
        assert h.app._filler_say(turn, state, sf.KIND_SLOW) is False
        assert time.monotonic() - start < 0.5
    finally:
        state.gate.release()
    assert _dropped(h, sf.DROP_GATE_HELD) == 1
    assert _played_fillers(endpoint) == []


def test_the_turns_end_is_bounded_behind_a_stalled_speaker(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sf, "END_WAIT_S", 0.2)
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    turn, state = _here_turn(h)
    state.gate.acquire()  # a stalled speaker never lets go
    start = time.monotonic()
    h.app._fillers_end()
    assert time.monotonic() - start < 1.0
    state.gate.release()
    assert state.done.is_set()
    assert h.app._filler_say(turn, state, sf.KIND_SLOW) is False  # none after the end
    assert _dropped(h, sf.DROP_SUPERSEDED) == 1
    assert _played_fillers(endpoint) == []


# ── finding 3: "still" gives way to an answer sentence ready since due() ──────


def test_still_is_dropped_when_an_answer_sentence_became_ready() -> None:
    state = sf.TurnFillers(0.0, "he")
    state.filler_at = 3.0
    state.real_at = 9.5  # ready after due() judged it
    assert state.allowed(sf.KIND_STILL, 9.5) == sf.DROP_ANSWER_READY
    assert state.allowed(sf.KIND_STILL, 9.4) == sf.DROP_ANSWER_READY


# ── finding 4: a filler on a turn that then chose silence is noted ────────────


def test_a_filler_before_a_chosen_silence_is_noted_but_never_in_the_window(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast(monkeypatch)
    h, endpoint, _ = _app(harness, spoken_fillers=True)
    silence = _Gateway(monkeypatch, _sse({"tool_calls": [_call("stay_silent")]}))
    _delay(monkeypatch, silence, lambda: time.sleep(0.2))
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint)
    assert sf.APP_FILLERS_BEFORE_SILENCE in h.ledger_codes()
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    h.app.run_turn("ועוד שאלה")
    window = json.dumps(_chat_bodies(gateway)[-1]["messages"], ensure_ascii=False)
    assert not [p for p in _ALL if p in window]
    assert [r["text"] for r in _rows(h)] == [ANSWER]


# ── finding 5: the warm-up yields to a turn and is retried after a failure ────


def test_the_warm_up_never_competes_with_a_turns_answer(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _, synth = _app(harness, spoken_fillers=True)
    h.app._voice._phrases.clear()
    h.app._fillers = sf.FillerCounts()  # nothing warmed yet
    _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    _join_warm()
    phrases = [i for i, text in enumerate(synth.calls) if text in _ALL]
    answer = [i for i, text in enumerate(synth.calls) if text not in _ALL]
    assert phrases
    assert max(answer) < min(phrases)


def test_attaching_the_ear_warms_the_phrases_ahead_of_the_first_turn(harness: Any) -> None:
    h, _, _ = _app(harness, spoken_fillers=True)
    h.app._voice._phrases.clear()
    h.app._fillers = sf.FillerCounts()
    h.app.attach_ear("host2", FakeEndpoint())
    _join_warm()
    hebrew = {p for k in sf.PHRASES["he"].values() for p in k}
    assert hebrew <= set(h.app._voice._phrases)


def test_a_failed_warm_up_is_retried_later(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    h, _, synth = _app(harness, spoken_fillers=True)
    h.app._voice._phrases.clear()
    h.app._fillers = sf.FillerCounts()
    voice = h.app._voice
    inner = voice._synthesize

    def down(text: str, config: Any) -> bytes:
        raise OSError(f"tts down for {len(text)} characters ({type(config).__name__})")

    voice._synthesize = down
    h.app._fillers_warm("he")
    _join_warm()
    assert h.app._voice._phrases == {}
    monkeypatch.setattr(sf, "WARM_RETRY_S", 0.0)
    voice._synthesize = inner
    h.app._fillers_warm("he")
    _join_warm()
    assert len(h.app._voice._phrases) == sum(len(k) for k in sf.PHRASES["he"].values())


def test_a_failed_warm_up_waits_before_it_is_claimed_again() -> None:
    counts = sf.FillerCounts()
    assert counts.claim_warm("he", 1, 0.0) is True
    assert counts.claim_warm("he", 1, 0.0) is False  # one warm-up at a time
    counts.warm_done("he", 1, False, 10.0)
    assert counts.claim_warm("he", 1, 10.0 + sf.WARM_RETRY_S - 1) is False
    assert counts.claim_warm("he", 1, 10.0 + sf.WARM_RETRY_S) is True
    counts.warm_done("he", 1, True, 50.0)
    assert counts.claim_warm("he", 1, 1e6) is False  # warmed for this voice
    assert counts.claim_warm("he", 2, 1e6) is True  # a new voice


# ── finding 6: one think filler a turn; the tool is not offered once it thinks ─


def test_a_second_think_call_says_no_second_filler_and_the_tool_is_withdrawn(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    switches = {"spoken_thinking_off": True, "spoken_think_tool": True, "spoken_fillers": True}
    h, _, _ = _app(harness, **switches)
    think = _sse({"tool_calls": [_call(sf.THINK_TOOL)]})
    gateway = _Gateway(monkeypatch, think, think, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    assert _kinds(h) == [sf.KIND_THINK]
    bodies = _chat_bodies(gateway)
    first = [t["function"]["name"] for t in bodies[0]["tools"]]
    later = [t["function"]["name"] for t in bodies[1].get("tools") or []]
    assert sf.THINK_TOOL in first
    assert later == [n for n in first if n != sf.THINK_TOOL]  # every other tool as it was


# ── finding 8: a rethink filler never lands between two preamble sentences ────


def test_a_rethink_filler_is_dropped_while_words_are_still_being_said(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sf, "RETHINK_WAIT_S", 0.05)
    switches = {"spoken_stream": True, "spoken_thinking_off": True, "spoken_think_tool": True}
    h, endpoint, _ = _app(harness, spoken_fillers=True, **switches)
    voice = h.app._voice
    inner = voice._synthesize

    def slow(text: str, config: Any) -> bytes:
        if PREAMBLE in text:
            time.sleep(0.5)
        return inner(text, config)

    voice._synthesize = slow
    rushed = _sse(*_content(f"{PREAMBLE} "), {"tool_calls": [_call(sf.THINK_TOOL)]})
    _Gateway(monkeypatch, rushed, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    assert _played_fillers(endpoint) == []
    assert _dropped(h, sf.DROP_STILL_SPEAKING) == 1


# ── finding 9: no think tool once the gateway refused the thinking field ──────


def test_a_refused_thinking_field_withdraws_the_think_tool(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _, _ = _app(harness, spoken_thinking_off=True, spoken_think_tool=True)
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))

    def urlopen(request: Any, timeout: float = 0) -> Any:
        if "chat_template_kwargs" in json.loads(request.data):
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(b"{}"))
        return gateway.urlopen(request, timeout)

    monkeypatch.setattr(app_module.urllib.request, "urlopen", urlopen)
    assert h.app.status()["spoken_think_tool"]["effective"] is True
    h.app.run_turn(SPEECH)
    h.app.run_turn("ועוד שאלה")
    names = [t["function"]["name"] for t in _chat_bodies(gateway)[-1].get("tools") or []]
    assert sf.THINK_TOOL not in names
    status = h.app.status()["spoken_think_tool"]
    assert status["effective"] is False
    assert status["reason"] == sf.THINK_REASON_REFUSED


# ── finding 10: a filler may fail; the turn may not ───────────────────────────


def test_a_failing_filler_start_does_not_fail_the_turn(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, spoken_fillers=True)

    def broken(start_at: float, language: str) -> Any:
        raise RuntimeError(f"no fillers at {start_at} in {language}")

    monkeypatch.setattr(sf, "TurnFillers", broken)
    _Gateway(monkeypatch, *_tool_then_answer())
    result = h.app.run_turn(SPEECH)
    assert result.spoken == ANSWER
    assert _rows(h)[-1]["text"] == ANSWER
    assert "fillers" not in _rows(h)[-1]
    assert h.app.status()["turns"]["failed"] == 0
    assert h.app._voice_turn is None
    assert _said_count(h) == 0
    assert _played_fillers(endpoint) == []
