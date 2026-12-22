"""A rig for the spoken fillers and think tool tests, on the spoken stream's rig.

Driven through the real gateway seam with ``urlopen`` faked (the spoken stream's rig), so what
is asserted is the request body on the wire, what the voice played and in which order, the
transcript row and the status.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import spoken_fillers as sf
from embodiment.daemon.app import AppConfig
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import SPEECH, FakeEndpoint
from tests.test_daemon_spoken_stream import (
    ANSWER,
    FIRST,
    SECOND,
    _chat_bodies,
    _content,
    _Gateway,
    _record,
    _rows,
    _said,
    _sse,
)

#: Re-exported for the two test files (the spoken stream's rig, and this one).
__all__ = [
    "ANSWER",
    "FIRST",
    "HE",
    "SECOND",
    "SPEECH",
    "_ALL",
    "_app",
    "_call",
    "_chat_bodies",
    "_content",
    "_delay",
    "_fast",
    "_fillers",
    "_join_warm",
    "_Gateway",
    "_kinds",
    "_pcm",
    "_played_fillers",
    "_record",
    "_rows",
    "_said",
    "_sse",
    "_tool_then_answer",
]

HE = sf.PHRASES["he"]
_ALL = [p for lang in sf.PHRASES.values() for kind in lang.values() for p in kind]


def _pcm(text: str) -> bytes:
    raw = text.encode("utf-8")
    return raw + b"\x00" * (len(raw) % 2)


class _Synth:
    """Each text synthesizes to its own bytes, so what was played can be named."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, text: str, config: Any) -> bytes:
        self.calls.append(text)
        return _pcm(text)


class _Quiet(FakeEndpoint):
    """Sounding exactly while the voice has audio queued (the fake's own never resets)."""

    voice: Any = None

    @property
    def playing(self) -> bool:
        return self.voice is not None and self.voice.queued_audio_s() > 0


def _app(harness: Any, **switches: Any) -> tuple[Any, FakeEndpoint, _Synth]:
    synth = _Synth()
    holder = app_module.RoleHolder()
    config = AppConfig(poll_interval_s=0.01, **switches)
    built: list[Any] = []  # the seam records as the daemon's does (late-bound)
    seam = app_module.gateway_seam(
        AppConfig(gateway_url="http://g.invalid"),
        holder,
        record=lambda code, reason: built[0].app._record(code, reason, once=True),
    )
    endpoint = _Quiet()
    lanes = app_module.AppLanes(recall_spawn=_support._sync_spawn, role_holder=holder)
    h = harness(complete=seam, lanes=lanes, config=config, synthesize=synth)
    built.append(h)
    h.app.attach_ear("host", endpoint)
    endpoint.voice = h.app._voice
    for phrase in _ALL:  # kept ahead, as the warm-up would
        h.app._voice.keep_phrase(phrase)
    _join_warm()  # the warm-up the attach started, done before the test looks
    endpoint.played.clear()
    synth.calls.clear()
    h.clear()
    return h, endpoint, synth


def _join_warm() -> None:
    """Wait (bounded) for every phrase warm-up thread to end."""
    for thread in threading.enumerate():
        if thread.name == "fillers-warm":
            thread.join(5.0)


def _call(name: str, arguments: str = "{}") -> dict[str, Any]:
    return {
        "index": 0,
        "id": "c1",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _tool_then_answer(name: str = "no_such_tool", arguments: str = "{}") -> list[Any]:
    return [_sse({"tool_calls": [_call(name, arguments)]}), _sse(*_content(ANSWER))]


def _fillers(h: Any) -> list[dict[str, Any]]:
    return _rows(h)[-1].get("fillers", [])


def _kinds(h: Any) -> list[str]:
    return [f["kind"] for f in _fillers(h)]


def _played_fillers(endpoint: FakeEndpoint) -> list[str]:
    return [p for p in _ALL if _pcm(p) in endpoint.played]


def _delay(monkeypatch: pytest.MonkeyPatch, gateway: _Gateway, during: Callable[[], None]) -> None:
    """Each chat call runs *during* (on the turn's thread) before it answers."""

    def urlopen(request: Any, timeout: float = 0) -> Any:
        if json.loads(request.data).get("messages"):
            during()
        return gateway.urlopen(request, timeout)

    monkeypatch.setattr(app_module.urllib.request, "urlopen", urlopen)


def _fast(monkeypatch: pytest.MonkeyPatch, still: float = 60.0) -> None:
    monkeypatch.setattr(sf, "SLOW_START_S", 0.05)
    monkeypatch.setattr(sf, "TICK_S", 0.01)
    monkeypatch.setattr(sf, "STILL_EVERY_S", still)
