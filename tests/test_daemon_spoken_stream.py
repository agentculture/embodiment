"""The daemon's half of ``EMBODIMENT_SPOKEN_STREAM`` and ``EMBODIMENT_SPOKEN_THINKING``.

Driven through the real gateway seam with ``urlopen`` faked, so what is asserted is the
request body on the wire, what the voice synthesized and when, and what it played.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Union

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import spoken_stream as spoken_stream_module
from embodiment.daemon.app import AppConfig
from embodiment.daemon.app.env import _spoken_switches
from embodiment.daemon.app.turns import _VoiceTurn
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import SPEECH, FakeEndpoint

harness = _support.harness

FIRST = "Today the harbour bridge is closed, and the ferry runs every twenty minutes instead."
SECOND = "Take the early one."
ANSWER = f"{FIRST} {SECOND}"
PCM = b"\x10\x00" * 240

Line = Union[bytes, Callable[[], None]]


def _sse(*deltas: dict[str, Any]) -> list[Line]:
    lines: list[Line] = [
        f"data: {json.dumps({'choices': [{'index': 0, 'delta': d}]})}\n".encode() for d in deltas
    ]
    return [*lines, b"data: [DONE]\n"]


def _content(*pieces: str) -> list[dict[str, Any]]:
    return [{"content": piece} for piece in pieces]


class _Stream:
    headers = {"Content-Type": "text/event-stream"}

    def __init__(self, lines: list[Line]) -> None:
        self.lines = lines

    def __enter__(self) -> "_Stream":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False

    def __iter__(self) -> Iterator[bytes]:
        for line in self.lines:
            if callable(line):
                line()
            else:
                yield line


class _Plain(_Stream):
    headers = {"Content-Type": "application/json"}

    def __init__(self, content: str, tool_calls: Optional[list[Any]] = None) -> None:
        super().__init__([])
        message: dict[str, Any] = {"content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        self.body = json.dumps({"choices": [{"message": message}], "usage": {}}).encode()

    def read(self, *args: Any) -> bytes:
        return self.body


class _Gateway:
    """``urlopen`` faked: each chat call answers the next scripted reply (streamed when the
    body asks for it); every body is kept."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *steps: list[Line]) -> None:
        self.steps = list(steps)
        self.bodies: list[dict[str, Any]] = []
        monkeypatch.setattr(app_module.urllib.request, "urlopen", self.urlopen)

    def urlopen(self, request: Any, timeout: float = 0) -> Any:
        body = json.loads(request.data)
        self.bodies.append(body)
        lines = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if body.get("stream"):
            return _Stream(lines)
        return _Plain(*_assembled(lines))


def _assembled(lines: list[Line]) -> tuple[str, list[Any]]:
    content, calls = "", []
    for line in lines:
        if isinstance(line, bytes) and line.startswith(b"data: {"):
            delta = json.loads(line[6:])["choices"][0]["delta"]
            content += delta.get("content", "")
            calls += delta.get("tool_calls", [])
    return content, calls


class _Synth:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.first = threading.Event()

    def __call__(self, text: str, config: Any) -> bytes:
        self.calls.append(text)
        self.first.set()
        return PCM


def _app(harness: Any, *, stream: bool = False, thinking_off: bool = False, **kw: Any) -> Any:
    holder = app_module.RoleHolder()
    config = AppConfig(poll_interval_s=0.01, spoken_stream=stream, spoken_thinking_off=thinking_off)
    seam = app_module.gateway_seam(AppConfig(gateway_url="http://g.invalid"), holder)
    endpoint = FakeEndpoint()
    lanes = app_module.AppLanes(recall_spawn=_support._sync_spawn, role_holder=holder)
    h = harness(complete=seam, lanes=lanes, config=config, **kw)
    h.app.attach_ear("host", endpoint)
    endpoint.played.clear()  # the ear's warm-up is not this turn's audio
    h.clear()
    return h, endpoint


def _chat_bodies(gateway: _Gateway) -> list[dict[str, Any]]:
    return [b for b in gateway.bodies if b.get("messages")]


def _said(h: Any) -> list[str]:
    return [e.data["text"] for e in h.events("reply")]


# ── switches off: the wire and the record are what they were ─────────────────


def test_switches_off_a_spoken_turn_sends_no_stream_and_no_template_kwargs(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, synthesize=synth)
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    body = _chat_bodies(gateway)[0]
    assert "stream" not in body
    assert "chat_template_kwargs" not in body
    assert synth.calls == [FIRST, SECOND]
    status = h.app.status()
    assert status["spoken_stream"]["enabled"] is False
    assert status["spoken_stream"]["prefetch"] is None
    assert status["spoken_thinking"]["enabled"] is False
    assert "first_sentence_at" not in status["turns"]["recent"][-1]


def test_the_switch_words_and_their_validity() -> None:
    on = _spoken_switches({"EMBODIMENT_SPOKEN_STREAM": "on", "EMBODIMENT_SPOKEN_THINKING": "off"})
    assert on == {
        "spoken_stream": True,
        "spoken_stream_valid": True,
        "spoken_thinking_off": True,
        "spoken_thinking_valid": True,
    }
    unset = _spoken_switches({})
    assert not unset["spoken_stream"]
    assert not unset["spoken_thinking_off"]
    odd = _spoken_switches({"EMBODIMENT_SPOKEN_STREAM": "fast", "EMBODIMENT_SPOKEN_THINKING": "x"})
    assert not odd["spoken_stream"]
    assert not odd["spoken_stream_valid"]
    assert not odd["spoken_thinking_valid"]
    assert not _spoken_switches({"EMBODIMENT_SPOKEN_THINKING": "on"})["spoken_thinking_off"]


# ── spoken thinking off ───────────────────────────────────────────────────────


def test_thinking_off_adds_the_field_on_spoken_turns_only(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _ = _app(harness, thinking_off=True, synthesize=_Synth())
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    spoken = _chat_bodies(gateway)[-1]
    assert spoken["chat_template_kwargs"] == {"enable_thinking": False}
    assert "stream" not in spoken  # the two switches are independent
    h.app.controls().chat("typed question", None, None)
    typed = _chat_bodies(gateway)[-1]
    assert "chat_template_kwargs" not in typed
    status = h.app.status()["spoken_thinking"]
    assert status["enabled"] is True
    assert status["sends"] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_both_switches_together_stream_without_thinking(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _ = _app(harness, stream=True, thinking_off=True, synthesize=_Synth())
    gateway = _Gateway(monkeypatch, _sse(*_content(ANSWER)))
    h.app.run_turn(SPEECH)
    body = _chat_bodies(gateway)[-1]
    assert body["stream"] is True
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


# ── spoken stream on ──────────────────────────────────────────────────────────


def _wait_played(endpoint: FakeEndpoint, count: int) -> int:
    deadline = time.monotonic() + 5.0
    while len(endpoint.played) < count and time.monotonic() < deadline:
        time.sleep(0.005)
    return len(endpoint.played)


def _rows(h: Any) -> list[dict[str, Any]]:
    sessions = Path(h.state.dir) / "sessions"
    return [
        json.loads(line)
        for log in sessions.iterdir()
        if log.is_file()
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line).get("role") == "assistant"
    ]


def _record(h: Any) -> dict[str, Any]:
    return h.app.status()["turns"]["recent"][-1]


def test_the_first_sentence_is_spoken_before_the_completion_ends(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, endpoint = _app(harness, stream=True, synthesize=synth)
    seen: dict[str, Any] = {}

    def wait_for_speech() -> None:
        seen["played_before_end"] = _wait_played(endpoint, 2)  # the head and the rest

    lines = _sse(*_content(FIRST, " Take", " the early one."))
    lines.insert(2, wait_for_speech)  # after "Take": the first sentence is complete
    gateway = _Gateway(monkeypatch, lines)
    result = h.app.run_turn(SPEECH)
    assert _chat_bodies(gateway)[0]["stream"] is True
    assert seen["played_before_end"] == 2
    assert result.spoken == ANSWER
    head, rest = FIRST.split(", ", 1)
    assert synth.calls == [f"{head},", rest, SECOND]  # each piece once, in order
    assert len(endpoint.played) == 3  # nothing said twice
    assert _said(h) == [FIRST, SECOND]
    record = _record(h)
    assert record["streamed_sentences"] == 2
    assert record["spoken_differs"] is False
    assert record["first_piece_chars"] == len(head) + 1
    assert record["sentence_to_synth_start_ms"] is not None
    assert record["first_synth_at"] is not None
    assert _rows(h)[-1]["said"] == ANSWER


def test_a_tool_rounds_preamble_is_spoken_once_and_no_tool_text_is(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, stream=True, synthesize=synth)
    call = {
        "index": 0,
        "id": "c1",
        "type": "function",
        "function": {"name": "no_such_tool", "arguments": '{"q": "zebra"}'},
    }
    preamble = _sse(*_content("Let me look that up. ", "One moment."), {"tool_calls": [call]})
    answer = _sse(*_content("Let me look that up. ", FIRST, " ", SECOND))  # repeats it
    _Gateway(monkeypatch, preamble, answer)
    h.app.run_turn(SPEECH)
    said = _said(h)
    assert said == ["Let me look that up.", "One moment.", FIRST, SECOND]
    assert not [c for c in synth.calls if "no_such_tool" in c or "zebra" in c]
    assert _record(h)["spoken_differs"] is True  # "One moment." is not in the checked reply
    assert h.app.status()["spoken_stream"]["differed"] == 1


def test_a_check_that_changes_the_reply_after_speech_speaks_its_correction(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, stream=True, synthesize=synth)
    checks = h.app._reply_checks
    correction = "Correction: nothing was sent."

    def corrected(*args: Any) -> str:
        return f"{checks(*args)}\n\n{correction}"

    monkeypatch.setattr(h.app, "_reply_checks", corrected)
    _Gateway(monkeypatch, _sse(*_content(FIRST, " ", SECOND)))
    result = h.app.run_turn(SPEECH)
    assert _said(h) == [FIRST, SECOND, correction]  # said after what was already spoken
    assert result.spoken.endswith(correction)
    assert _rows(h)[-1]["text"].endswith(correction)
    assert _record(h)["spoken_differs"] is True
    assert h.app.status()["spoken_stream"]["differed"] == 1


def test_the_reply_checks_apply_to_what_is_prepared_spoken_and_logged(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, stream=True, synthesize=synth)
    forged = "[done: posted the question to the mesh]\n"
    _Gateway(monkeypatch, _sse(*_content(forged, FIRST, " ", SECOND)))
    result = h.app.run_turn(SPEECH)
    assert "[done:" not in result.spoken
    assert not [c for c in synth.calls if "[done:" in c]
    assert not [s for s in _said(h) if "[done:" in s]
    assert app_module.APP_ACTION_RECORD_FORGED in h.ledger_codes()


def test_a_record_line_cut_across_sentences_is_never_spoken(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, stream=True, synthesize=synth)
    _Gateway(monkeypatch, _sse(*_content("[done: asked. ", "the mesh]\n", FIRST, " ", SECOND)))
    h.app.run_turn(SPEECH)
    assert not [c for c in synth.calls if "[done:" in c]


def test_a_barge_in_mid_stream_stops_speech_and_the_row_says_what_was_said(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, endpoint = _app(harness, stream=True, synthesize=synth)

    def barge_in() -> None:
        _wait_played(endpoint, 2)
        h.app._on_event(wire.SpeechStarted(item_id="i2"))

    lines = _sse(*_content(FIRST, " Take", " the early one.", " A third one."))
    lines.insert(2, barge_in)  # the first sentence was spoken
    _Gateway(monkeypatch, lines)
    h.app.run_turn(SPEECH)
    assert SECOND not in synth.calls
    assert _said(h) == [FIRST]
    assert h.app.status()["turns"]["superseded"] == 1
    row = _rows(h)[-1]
    assert row["said"] == FIRST
    assert row["text"] == f"{ANSWER} A third one."
    assert row["superseded"] is True
    assert row["spoken_differs"] is False


def test_a_translated_turn_does_not_stream_its_draft(harness: Any) -> None:
    h, _ = _app(harness, stream=True, synthesize=_Synth())
    turn = _VoiceTurn(serial=1, thread=threading.get_ident(), query="q", window=[], clock="")
    assert h.app._spoken_sink(turn, object()) is None
    assert h.app._spoken_sink(turn, None) is not None
    assert h.app._spoken_sink(None, None) is None


def test_a_broken_prepare_is_recorded_once_and_the_turn_is_spoken(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, stream=True, synthesize=synth)

    def broken(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("prepare broke")

    monkeypatch.setattr(h.app._voice, "prepare", broken)
    _Gateway(monkeypatch, _sse(*_content(FIRST, " ", SECOND)))
    result = h.app.run_turn(SPEECH)
    assert result.spoken == ANSWER
    assert _said(h) == [FIRST, SECOND]
    assert spoken_stream_module.APP_SPOKEN_STREAM_FAILED in h.ledger_codes()
