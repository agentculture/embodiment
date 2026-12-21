"""The spoken stream under the barge-in decider (all three switches on): an onset no longer
pauses her and the stream goes on; a decided barge-in drops what was not yet said; sustained
speech holds the next streamed sentence until it is decided; every streamed sentence is what
the decider is told Gwen was saying."""

from __future__ import annotations

import time
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import barge_decider as barge_module
from embodiment.daemon.app import AppConfig
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._barge_decider_support import FakeDecider, PausableEndpoint
from tests.test_daemon_spoken_stream import (
    FIRST,
    SECOND,
    _content,
    _Gateway,
    _said,
    _sse,
    _Synth,
    _wait_played,
)

harness = _support.harness

THIRD = "It leaves at seven."


def _app(harness: Any, decider: FakeDecider, synth: _Synth) -> tuple[Any, PausableEndpoint]:
    holder = app_module.RoleHolder()
    config = AppConfig(
        poll_interval_s=0.01,
        spoken_stream=True,
        spoken_thinking_off=True,
        barge_decider=True,
    )
    seam = app_module.gateway_seam(AppConfig(gateway_url="http://g.invalid"), holder)
    lanes = app_module.AppLanes(
        recall_spawn=_support._sync_spawn, role_holder=holder, barge_decider=decider
    )
    endpoint = PausableEndpoint(name="host")
    h = harness(complete=seam, lanes=lanes, config=config, synthesize=synth)
    h.app.attach_ear("host", endpoint)
    h.timers = []
    h.app._barge_spawn = lambda job: job()
    h.app._barge_timer = lambda delay, job: h.timers.append((delay, job))
    endpoint.played.clear()
    h.clear()
    return h, endpoint


def _words(h: Any, text: str) -> None:
    h.app._on_event(wire.SpeechStopped(item_id="i1"))
    h.app._on_event(wire.TranscriptionCompleted(text=text, item_id="i1"))


def _onset(h: Any) -> None:
    h.app._on_event(wire.SpeechStarted(item_id="i1"))


def _sustain(h: Any) -> None:
    """The segment is still going when its onset bound runs out: she pauses."""
    for delay, job in list(h.timers):
        if delay == barge_module.ONSET_BOUND_S:
            job()


THREE = _sse(*_content(FIRST, " Take", " the early one.", f" {THIRD}"))


def _run(h: Any, monkeypatch: pytest.MonkeyPatch, hooks: dict[int, Any]) -> Any:
    lines = list(THREE)
    for at in sorted(hooks, reverse=True):
        lines.insert(at, hooks[at])
    _Gateway(monkeypatch, lines)
    return h.app.run_turn("which ferry")


def test_an_onset_mid_stream_does_not_pause_and_words_not_for_her_change_nothing(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    decider = FakeDecider(probability=0.0)
    h, endpoint = _app(harness, decider, _Synth())

    def someone_else_speaks() -> None:
        _wait_played(endpoint, 2)  # the first sentence (head and rest) is out
        _onset(h)
        _words(h, "pass the salt")

    result = _run(h, monkeypatch, {2: someone_else_speaks})
    assert (endpoint.paused, endpoint.resumed) == (0, 0)  # no pause at an onset
    assert _said(h) == [FIRST, SECOND, THIRD]  # she kept speaking, nothing lost or twice
    assert result.spoken == f"{FIRST} {SECOND} {THIRD}"
    assert h.app.status()["turns"]["superseded"] == 0
    assert FIRST in decider.states[0]  # the streamed sentence is what she was saying
    assert h.app.status()["barge_decider"]["decided_not_for_her"] == 1


def test_a_decided_barge_in_mid_stream_drops_what_was_not_yet_said(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    decider = FakeDecider(probability=0.9)
    synth = _Synth()
    h, endpoint = _app(harness, decider, synth)

    def the_person_speaks_to_her() -> None:
        _wait_played(endpoint, 2)
        _onset(h)
        _words(h, "wait")

    _run(h, monkeypatch, {2: the_person_speaks_to_her})
    assert _said(h) == [FIRST]
    assert SECOND not in synth.calls
    assert THIRD not in synth.calls
    assert endpoint.paused == 0
    assert h.app.status()["turns"]["superseded"] == 1
    assert h.app.status()["barge_decider"]["decided_barge_in"] == 1


def _held(h: Any, endpoint: PausableEndpoint, seen: dict[str, Any]) -> Any:
    def hold() -> None:  # after SECOND is complete: the speaker waits on the floor
        time.sleep(0.3)
        seen["played_while_held"] = len(endpoint.played)

    def start() -> None:
        _wait_played(endpoint, 2)
        _onset(h)
        _sustain(h)
        seen["paused"] = endpoint.paused

    return start, hold


def test_sustained_speech_holds_the_next_streamed_sentence_then_a_resume_lets_it_go(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint = _app(harness, FakeDecider(), _Synth())
    seen: dict[str, Any] = {}
    start, hold = _held(h, endpoint, seen)

    def settle() -> None:
        hold()
        _words(h, "")  # an empty transcript: she resumes

    _run(h, monkeypatch, {2: start, 4: settle})
    assert seen["paused"] == 1
    assert seen["played_while_held"] == 2  # SECOND waited on the floor
    assert endpoint.resumed == 1
    assert _said(h) == [FIRST, SECOND, THIRD]
    assert h.app.status()["turns"]["superseded"] == 0


def test_sustained_speech_then_a_barge_in_never_says_the_held_sentence(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, endpoint = _app(harness, FakeDecider(probability=0.9), synth)
    seen: dict[str, Any] = {}
    start, hold = _held(h, endpoint, seen)

    def barge() -> None:
        hold()
        _words(h, "Gwen, stop, I want to ask something else")

    _run(h, monkeypatch, {2: start, 4: barge})
    assert seen["played_while_held"] == 2
    assert _said(h) == [FIRST]  # SECOND was prepared ahead but never handed to the voice
    assert len(endpoint.played) == 2
    assert THIRD not in synth.calls
    assert h.app.status()["turns"]["superseded"] == 1
