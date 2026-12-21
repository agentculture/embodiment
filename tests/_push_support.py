"""Shared fakes, helpers and fixtures for the `test_push` parts (moved verbatim)."""

from __future__ import annotations

import base64
import os
import stat
from pathlib import Path

import pytest

from embodiment.push.service import PushService

SUBJECT = "https://gwen.example.test"


HOST = "fcm.googleapis.com"  # on the allow-list of push services (review S8)


ENDPOINT = f"https://{HOST}/fcm/send/"


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def browser_keys() -> dict[str, str]:
    """A made-up browser's keys, built at run time: a real P-256 point and 16 bytes."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    point = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    return {"p256dh": b64url(point), "auth": b64url(os.urandom(16))}


def subscription(tag: str = "a") -> dict:
    return {"endpoint": ENDPOINT + tag + "x" * 20, "keys": browser_keys()}


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class FakeSender:
    """Records each call and answers a status per endpoint (default 201)."""

    def __init__(self, answers: dict[str, object] | None = None) -> None:
        self.calls: list[tuple[dict, str, str, str]] = []
        self.answers = answers or {}

    def __call__(self, info, payload, subject, urgency):
        self.calls.append((info, payload, subject, urgency))
        return self.answers.get(info["endpoint"], 201)


@pytest.fixture
def state(tmp_path):
    return tmp_path / "state"


def make(state, sender=None, subject=SUBJECT) -> tuple[PushService, FakeSender]:
    fake = sender or FakeSender()
    return PushService.open(state, subject, fake), fake


# -- the real sender, with the HTTP call made up (h68) -----------------------------------
class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status_code = status
        self.reason = "made up"
        self.text = ""
        self.headers: dict = {}


def real_service(state, monkeypatch, status):
    import requests

    posts: list[tuple[tuple, dict]] = []

    def fake_post(*args, **kwargs):
        posts.append((args, kwargs))
        return FakeResponse(status)

    monkeypatch.setattr(requests, "post", fake_post)
    return PushService.open(state, SUBJECT), posts
