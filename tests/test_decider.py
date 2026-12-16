"""The decider client (D5, the owner's decision of 2026-12-13): one ``POST /v1/systemone`` to
the gateway's ``decider`` role, a probability per question, errors as declared codes.

No test reaches a gateway: the transport is injected. The key is built at run time.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
from typing import Any, Optional

import pytest

from embodiment import decider as decider_module
from embodiment.decider import DeciderClient

GATEWAY = "http://127.0.0.1:9"
KEY = "-".join(("gw", "test", "k3y"))
STATE = "A person said: hello"
QUESTIONS = {"asked": "Did the person ask?", "matches": "Is it the same?"}


def answer_body(**probabilities: float) -> bytes:
    answers = {name: {"type": "noul", "noul": value} for name, value in probabilities.items()}
    return json.dumps({"model": "clef", "answers": answers}).encode()


class Transport:
    """Records each request; answers ``(status, body)`` or raises what it is given."""

    def __init__(
        self,
        status: int = 200,
        body: bytes = b"",
        raises: Optional[BaseException] = None,
        wait: float = 0.0,
    ) -> None:
        self.status, self.body, self.raises, self.wait = status, body, raises, wait
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, headers: dict, body: bytes, timeout: float) -> tuple[int, bytes]:
        self.calls.append(
            {"url": url, "headers": headers, "body": json.loads(body), "timeout": timeout}
        )
        if self.wait:
            threading.Event().wait(self.wait)
        if self.raises is not None:
            raise self.raises
        return self.status, self.body


def client(transport: Transport, **kwargs: Any) -> DeciderClient:
    return DeciderClient(GATEWAY, KEY, transport=transport, **kwargs)


def test_the_deadline_is_a_named_choice() -> None:
    assert decider_module.DECIDER_DEADLINE_S == pytest.approx(2.5)


def test_one_post_to_systemone_with_the_domain_header_and_the_key() -> None:
    transport = Transport(body=answer_body(asked=0.9, matches=0.8))
    client(transport, domain="general").ask(STATE, QUESTIONS)
    (call,) = transport.calls
    assert call["url"] == f"{GATEWAY}/v1/systemone"
    assert call["headers"]["X-Lobes-Model"] == "decider:general"
    assert call["headers"]["Authorization"] == f"Bearer {KEY}"


def test_the_body_is_the_state_and_typed_noul_questions() -> None:
    transport = Transport(body=answer_body(asked=0.9, matches=0.8))
    client(transport).ask(STATE, QUESTIONS)
    body = transport.calls[0]["body"]
    assert body["state"] == STATE
    assert body["questions"] == {
        name: {"type": "noul", "instructions": text} for name, text in QUESTIONS.items()
    }


def test_an_answer_is_one_probability_per_question() -> None:
    transport = Transport(body=answer_body(asked=0.9, matches=0.25))
    got = client(transport).ask(STATE, QUESTIONS)
    assert got.code == ""
    assert got.probabilities == {"asked": 0.9, "matches": 0.25}


@pytest.mark.parametrize(
    ("status", "error", "code"),
    [
        (404, "role_infeasible", decider_module.DECIDER_NOT_SERVED),
        (404, "model_not_found", decider_module.DECIDER_DOMAIN_UNKNOWN),
        (503, "backend_unavailable", decider_module.DECIDER_UNAVAILABLE),
        (401, "unauthorized", decider_module.DECIDER_REFUSED),
    ],
)
def test_an_error_answer_is_a_declared_code(status: int, error: str, code: str) -> None:
    body = json.dumps({"error": {"code": error, "message": "no"}}).encode()
    got = client(Transport(status=status, body=body)).ask(STATE, QUESTIONS)
    assert got.code == code
    assert got.probabilities is None


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps({"answers": {"asked": {"type": "noul", "noul": 0.9}}}).encode(),  # one missing
        answer_body(asked=1.5, matches=0.2),
        json.dumps({"answers": {"asked": {"noul": "high"}, "matches": {"noul": 0.1}}}).encode(),
    ],
)
def test_an_answer_of_another_shape_is_a_bad_answer(body: bytes) -> None:
    got = client(Transport(body=body)).ask(STATE, QUESTIONS)
    assert got.code == decider_module.DECIDER_BAD_ANSWER


def test_a_gateway_that_does_not_answer_is_unavailable() -> None:
    transport = Transport(raises=urllib.error.URLError("connection refused"))
    assert client(transport).ask(STATE, QUESTIONS).code == decider_module.DECIDER_UNAVAILABLE


def test_a_slow_decider_returns_within_the_deadline() -> None:
    transport = Transport(body=answer_body(asked=0.9, matches=0.9), wait=2.0)
    started = time.monotonic()
    got = client(transport, deadline=0.2).ask(STATE, QUESTIONS)
    assert time.monotonic() - started < 0.2 + 0.5
    assert got.code == decider_module.DECIDER_TIMEOUT


def test_the_key_is_in_no_code_reason_or_repr() -> None:
    error = urllib.error.URLError(f"failed with {KEY}")
    made = client(Transport(raises=error))
    got = made.ask(STATE, QUESTIONS)
    assert KEY not in json.dumps(got.__dict__, default=str)
    assert KEY not in repr(made)


def test_the_latency_is_kept() -> None:
    got = client(Transport(body=answer_body(asked=0.9, matches=0.9))).ask(STATE, QUESTIONS)
    assert got.latency_s >= 0.0


def test_the_real_transport_refuses_a_url_that_is_not_http() -> None:
    with pytest.raises(ValueError):
        decider_module.urllib_transport("file:///etc/passwd", {}, b"{}", 0.1)
