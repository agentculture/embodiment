"""Part of the `test_push` tests (split by theme; helpers in `_push_support`)."""

from __future__ import annotations

from embodiment.push.sender import WebPushSender
from embodiment.push.service import PushService
from tests import _push_support as _support
from tests._push_support import ENDPOINT, SUBJECT, real_service, subscription

state = _support.state


def test_a_201_from_the_real_sender_is_a_sent_push(state, monkeypatch):
    service, posts = real_service(state, monkeypatch, 201)
    service.subscribe(subscription())
    assert service.notify("normal", 1).sent == 1
    assert len(posts) == 1


def test_the_body_on_the_wire_is_encrypted_and_not_the_payload(state, monkeypatch):
    service, posts = real_service(state, monkeypatch, 201)
    service.subscribe(subscription())
    service.notify("urgent", 1)
    body = posts[0][1]["data"]
    assert b"urgent" not in body
    assert b"count" not in body


def test_a_network_failure_is_a_value(state, monkeypatch):
    import requests

    def refuse(*args, **kwargs):
        raise requests.ConnectionError("made up")

    monkeypatch.setattr(requests, "post", refuse)
    service = PushService.open(state, SUBJECT)
    service.subscribe(subscription())
    result = service.notify("urgent", 1)
    assert result.failed == 1
    assert len(service.subscriptions.all()) == 1


def test_a_sender_without_a_key_answers_none():
    sender = WebPushSender(lambda: None)
    assert sender({"endpoint": ENDPOINT, "keys": {}}, "{}", SUBJECT, "normal") is None
    assert repr(sender) == "WebPushSender()"
