"""The daemon's half of ``EMBODIMENT_SPOKEN_THINK_TOOL``: the model turns thinking on for one
chain of one spoken turn."""

from __future__ import annotations

import threading
from typing import Any, Optional

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import spoken_fillers as sf
from embodiment.daemon.app.turns import _VoiceTurn
from tests import _daemon_app_support as _support
from tests._spoken_fillers_support import (
    ANSWER,
    HE,
    SECOND,
    SPEECH,
    _app,
    _call,
    _chat_bodies,
    _content,
    _Gateway,
    _kinds,
    _pcm,
    _played_fillers,
    _record,
    _rows,
    _sse,
    _tool_then_answer,
)

harness = _support.harness


# ── the think tool ────────────────────────────────────────────────────────────


def _thinking(**more: Any) -> dict[str, Any]:
    return {"spoken_thinking_off": True, "spoken_think_tool": True, **more}


def test_the_think_tool_thinks_for_the_rest_of_one_turns_chain(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, **_thinking(spoken_fillers=True))
    steps = [
        _sse({"tool_calls": [_call(sf.THINK_TOOL, '{"reason": "a plan"}')]}),
        _sse({"tool_calls": [_call("no_such_tool")]}),
        _sse(*_content(ANSWER)),
        _sse(*_content(SECOND)),
    ]
    gateway = _Gateway(monkeypatch, *steps)
    h.app.run_turn(SPEECH)
    bodies = _chat_bodies(gateway)
    assert sf.THINK_TOOL in [t["function"]["name"] for t in bodies[0]["tools"]]
    assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in bodies[1]
    assert "chat_template_kwargs" not in bodies[2]
    tool_result = [m for m in bodies[1]["messages"] if m.get("role") == "tool"]
    assert tool_result[0]["content"] == sf.THINK_TOOL_RESULT
    row = _rows(h)[-1]
    assert row["thought"] is True
    assert row["think_reasons"] == ["a plan"]
    assert _kinds(h) == ["think"]  # the tool round after it is too soon for a second
    assert endpoint.played[0] == _pcm(HE[sf.KIND_THINK][0])
    h.app.run_turn("ועוד שאלה")
    assert _chat_bodies(gateway)[-1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "thought" not in _rows(h)[-1]
    status = h.app.status()["spoken_think_tool"]
    assert status["effective"] is True
    assert status["calls"] == 1
    assert status["thought_turns"] == 1


def test_with_fillers_off_the_think_tool_thinks_silently(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, endpoint, _ = _app(harness, **_thinking(spoken_stream=True))
    gateway = _Gateway(monkeypatch, *_tool_then_answer(sf.THINK_TOOL))
    h.app.run_turn(SPEECH)
    bodies = _chat_bodies(gateway)
    assert bodies[1]["stream"] is True  # the same streaming, thinking on
    assert "chat_template_kwargs" not in bodies[1]
    assert _played_fillers(endpoint) == []
    assert _rows(h)[-1]["fillers"] == []
    assert _record(h)["streamed_sentences"] == 2


def test_a_typed_turn_is_not_offered_the_think_tool(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _, _ = _app(harness, **_thinking())
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    h.app.controls().chat("typed question", None, None)
    names = [t["function"]["name"] for t in _chat_bodies(gateway)[-1].get("tools", [])]
    assert sf.THINK_TOOL not in names


def test_a_prebound_seam_offers_no_think_tool_and_says_so(harness: Any) -> None:
    h, _, _ = _app(harness, **_thinking())
    turn = _VoiceTurn(serial=1, thread=threading.get_ident(), query="q", window=[], clock="")
    turn.fillers = sf.TurnFillers(0.0, "he")
    h.app._voice_turn = turn
    h.app._seam = None
    chain: Optional[Any] = h.app._fillers_chain("voice", None)
    assert chain is not None
    assert chain.offer_think is False
    assert app_module.APP_BOOTSTRAP_DEGRADED in h.ledger_codes()
    assert h.app._fillers_chain("voice", object()).offer_think is False  # translated
