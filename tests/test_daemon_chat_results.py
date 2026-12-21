"""A typed answer outlives its HTTP request (operator, 2026-10-31: "A then C"; "It also
solves recovering an answer after user left page").

The page names each chat with a ``request_id``. The daemon keeps that request's result,
pending then done, in a small bounded store served by ``chat_result(request_id)``, and
tags the turn's ``reply`` event with it. A request the chat route abandoned on its own
clock (``http-control-timeout``) still finishes, and its answer is still fetchable.
"""

from __future__ import annotations

import threading
from typing import Any

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app.dx import chat as app_chat
from tests import test_daemon_app as base
from tests.test_daemon_app import REPLY

harness = base.harness

TYPED = "מה שלומך?"
RID = "req-0123456789abcdef"


def test_a_named_request_is_done_with_the_same_result_the_route_returned(harness: Any) -> None:
    h = harness()
    controls = h.app.controls()
    answer = controls.chat(TYPED, None, RID)
    assert answer["ok"]
    assert answer["reply"] == REPLY
    stored = controls.chat_result(RID)
    assert stored["state"] == "done"
    for key in ("ok", "reply", "sources", "turn_serial", "turn_ref", "code", "fallback"):
        assert stored["result"][key] == answer[key]


def test_a_request_is_pending_while_its_turn_runs(harness: Any) -> None:
    seen: dict[str, Any] = {}
    release = threading.Event()

    def complete(messages: Any, tools: Any = None) -> Any:
        seen["during"] = h.app.controls().chat_result(RID)
        release.wait(5)
        return ModelResponse(content=REPLY, prompt_tokens=1, completion_tokens=1)

    h = harness(complete=complete)
    worker = threading.Thread(target=lambda: h.app.controls().chat(TYPED, None, RID))
    worker.start()
    release.set()
    worker.join(10)
    assert seen["during"] == {"state": "pending", "result": None}
    assert h.app.controls().chat_result(RID)["state"] == "done"


def test_an_unknown_or_malformed_request_id_is_unknown(harness: Any) -> None:
    h = harness()
    assert h.app.controls().chat_result("req-never-seen-000") == {
        "state": "unknown",
        "result": None,
    }
    for bad in ("", "../x", "a b", "x" * 200, None, 7, RID + "\n"):
        assert h.app.controls().chat_result(bad) == {"state": "unknown", "result": None}


def test_a_malformed_request_id_is_not_stored_but_the_turn_still_answers(harness: Any) -> None:
    h = harness()
    answer = h.app.controls().chat(TYPED, None, "../evil")
    assert answer["ok"]
    assert h.app.controls().chat_result("../evil")["state"] == "unknown"


def test_the_reply_event_carries_the_request_id(harness: Any) -> None:
    h = harness()
    h.app.controls().chat(TYPED, None, RID)
    replies = [e for e in h.events("reply") if e.data.get("typed")]
    assert replies
    assert replies[-1].data["request_id"] == RID


def test_a_chat_without_a_request_id_is_unchanged(harness: Any) -> None:
    h = harness()
    assert h.app.controls().chat(TYPED)["ok"]
    replies = [e for e in h.events("reply") if e.data.get("typed")]
    assert "request_id" not in replies[-1].data


def test_the_store_is_bounded_oldest_first(harness: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(app_chat, "MAX_CHAT_RESULTS", 2)
    h = harness()
    for n in range(3):
        h.app.controls().chat(TYPED, None, f"req-{n:016d}")
    states = [h.app.controls().chat_result(f"req-{n:016d}")["state"] for n in range(3)]
    assert states == ["unknown", "done", "done"]


def test_a_turn_that_raises_is_done_with_a_failure_not_pending_forever(
    harness: Any, monkeypatch: Any
) -> None:
    """Review of #117: the pending entry was only replaced on return, so a raise left it
    pending and the page said 'Still working' forever."""
    h = harness()

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("session error")

    monkeypatch.setattr(h.app, "_chat_outcome", boom)
    try:
        h.app.controls().chat(TYPED, None, RID)
    except RuntimeError:
        pass
    stored = h.app.controls().chat_result(RID)
    assert stored["state"] == "done"
    assert stored["result"]["ok"] is False
    assert stored["result"]["code"] == app_module.APP_CHAT_TURN_FAILED


def _late_result(h: Any) -> dict[str, Any]:
    stored = h.app.controls().chat_result(RID)
    assert stored["state"] == "done"
    return stored["result"]


def test_the_late_result_of_a_chosen_silence_carries_silent_true(
    harness: Any, monkeypatch: Any
) -> None:
    h = harness()
    outcome = {"ok": True, "reply": "", "sources": [], "silent": True}
    monkeypatch.setattr(h.app, "_chat_outcome", lambda *a: dict(outcome))
    h.app.controls().chat(TYPED, None, RID)
    result = _late_result(h)
    assert result["silent"] is True


def test_the_late_result_of_a_normal_turn_has_no_silent_key(harness: Any) -> None:
    h = harness()
    h.app.controls().chat(TYPED, None, RID)
    assert "silent" not in _late_result(h)


def test_the_late_result_of_a_failed_turn_has_no_silent_key(harness: Any, monkeypatch: Any) -> None:
    h = harness()

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("session error")

    monkeypatch.setattr(h.app, "_chat_outcome", boom)
    try:
        h.app.controls().chat(TYPED, None, RID)
    except RuntimeError:
        pass
    assert "silent" not in _late_result(h)
