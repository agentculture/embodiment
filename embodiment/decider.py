"""The decider: typed decisions from the gateway's ``decider`` role (D5; the owner's decision of
2026-12-13, "we need a model, like decision model we have, to decide").

One call: ``POST /v1/systemone`` with ``X-Lobes-Model: decider:<domain>``, a ``state`` (text)
and ``noul`` questions; the answer is the probability of "true" for each question, no prose
(lobes-cli ``docs/decider.md``). The gateway is the one the daemon already uses
(``EMBODIMENT_GATEWAY_URL``) and the key is its key (``EMBODIMENT_GATEWAY_KEY``).

The decider's own description lists ``guardrail_check`` among its responsibilities and
``security_decision`` as forbidden: what callers here ask of it is a guardrail check (did
the operator ask for this action?), never authentication.

Discipline, the embedder client's (:mod:`embodiment.vectors`): one POST, redirects refused,
the body read under a cap, the whole call under :data:`DECIDER_DEADLINE_S`. It never raises:
a failure is a declared code on the answer, built from the status alone; the key is in no
code, reason or ``repr``.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from embodiment.voice import _REDIRECT_REFUSING_OPENER, _read_bounded

DECIDER_ROUTE = "/v1/systemone"
DECIDER_HEADER = "X-Lobes-Model"
DEFAULT_DOMAIN = "general"
#: What the probe that worked sent as the body's model; the gateway routes by the header.
BODY_MODEL = "clef"
#: The whole decision's deadline. A choice: a decision took 0.7 s in the measurement of
#: 2026-12-13 and 1.1 s for the first call after a pause, and with 1.2 s the first live
#: decision inside the daemon timed out, so the deadline leaves room for a cold call.
#: It comes before the call to the core (2 s), so a run tool takes up to about 4.5 s, an
#: answer up to about 6.5 s (``embodiment explain``).
DECIDER_DEADLINE_S = 2.5
#: The largest answer read; a decision is a few hundred bytes.
MAX_RESPONSE_BYTES = 64 * 1024

DECIDER_NOT_SERVED = "decider-not-served"
DECIDER_DOMAIN_UNKNOWN = "decider-domain-unknown"
DECIDER_UNAVAILABLE = "decider-unavailable"
DECIDER_TIMEOUT = "decider-timeout"
DECIDER_BAD_ANSWER = "decider-bad-answer"
DECIDER_REFUSED = "decider-refused"
DECIDER_NOT_CONFIGURED = "decider-not-configured"
CODES = (
    DECIDER_NOT_SERVED,
    DECIDER_DOMAIN_UNKNOWN,
    DECIDER_UNAVAILABLE,
    DECIDER_TIMEOUT,
    DECIDER_BAD_ANSWER,
    DECIDER_REFUSED,
    DECIDER_NOT_CONFIGURED,
)

#: ``(url, headers, body, timeout) -> (status, raw body)``; may raise on a network failure.
Transport = Callable[[str, dict, bytes, float], tuple[int, bytes]]


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float) -> tuple[int, bytes]:
    """One POST; an HTTP error answer is a status and its body, not an exception."""
    if not url.startswith(("http://", "https://")):
        raise ValueError("gateway_url must be http(s)")
    request = urllib.request.Request(  # nosec B310 - scheme checked above
        url, data=body, headers=headers, method="POST"
    )
    try:
        with _REDIRECT_REFUSING_OPENER.open(  # nosec B310 - scheme checked, redirects refused
            request, timeout=timeout
        ) as response:
            return response.status, _read_bounded(
                response, max_bytes=MAX_RESPONSE_BYTES, deadline_s=timeout
            )
    except urllib.error.HTTPError as err:
        raw = (
            _read_bounded(err, max_bytes=MAX_RESPONSE_BYTES, deadline_s=timeout) if err.fp else b""
        )
        return err.code, raw


@dataclass(frozen=True)
class DeciderAnswer:
    """One decision: a probability per question, or a declared code (``""`` when answered)."""

    probabilities: Optional[dict[str, float]] = None
    code: str = ""
    latency_s: float = 0.0
    status: Optional[int] = field(default=None, compare=False)


def _error_word(raw: bytes) -> str:
    """The error's own word from an error body (``role_infeasible`` ...), or ``""``."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):  # a deeply nested body is no error word either
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        error = error.get("code") or error.get("type")
    return error if isinstance(error, str) else ""


def _code_for(status: int, raw: bytes) -> str:
    if status == 404:
        word = _error_word(raw)
        return DECIDER_NOT_SERVED if word == "role_infeasible" else DECIDER_DOMAIN_UNKNOWN
    if status in (502, 503, 504):
        return DECIDER_UNAVAILABLE
    return DECIDER_REFUSED


def _probabilities(raw: bytes, names: list[str]) -> Optional[dict[str, float]]:
    """Each question's ``noul`` probability, or ``None`` when the answer is another shape."""
    try:
        answers = json.loads(raw)["answers"]
        found = {name: answers[name]["noul"] for name in names}
    except (ValueError, KeyError, TypeError, RecursionError):  # deep nesting is a bad answer
        return None
    if not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v <= 1.0
        for v in found.values()
    ):
        return None
    return {name: float(value) for name, value in found.items()}


class DeciderClient:
    """``ask(state, questions)`` -> :class:`DeciderAnswer`. Never raises."""

    def __init__(
        self,
        gateway_url: str,
        api_key: str = "",
        *,
        domain: str = DEFAULT_DOMAIN,
        deadline: float = DECIDER_DEADLINE_S,
        transport: Optional[Transport] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = f"{gateway_url.rstrip('/')}{DECIDER_ROUTE}"
        self._key = api_key
        self.domain = domain
        self.deadline = float(deadline)
        self._transport = transport or urllib_transport
        self._clock = clock
        #: Answers of another shape (a deeply nested one included), counted.
        self.bad_answers = 0

    def __repr__(self) -> str:
        return f"DeciderClient(domain={self.domain!r}, deadline={self.deadline})"

    @staticmethod
    def request_body(state: str, questions: Mapping[str, str]) -> dict[str, Any]:
        """The body sent: the state and one ``noul`` question per name."""
        return {
            "model": BODY_MODEL,
            "state": state,
            "questions": {
                name: {"type": "noul", "instructions": text} for name, text in questions.items()
            },
        }

    def ask(self, state: str, questions: Mapping[str, str]) -> DeciderAnswer:
        headers = {"Content-Type": "application/json", DECIDER_HEADER: f"decider:{self.domain}"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        body = json.dumps(self.request_body(state, questions), ensure_ascii=False).encode()
        started = self._clock()
        box: list[Any] = []

        def call() -> None:
            try:
                box.append(self._transport(self._url, headers, body, self.deadline))
            except Exception:  # noqa: BLE001  # any network fault is "unavailable"; no text kept
                box.append(None)

        worker = threading.Thread(target=call, name="embodiment-decider", daemon=True)
        worker.start()
        worker.join(timeout=self.deadline)
        latency = self._clock() - started
        if not box:
            return DeciderAnswer(code=DECIDER_TIMEOUT, latency_s=latency)
        return self._read(box[0], list(questions), latency)

    def _read(self, got: Any, names: list[str], latency: float) -> DeciderAnswer:
        if not isinstance(got, tuple):
            return DeciderAnswer(code=DECIDER_UNAVAILABLE, latency_s=latency)
        status, raw = got
        if status != 200:
            return DeciderAnswer(code=_code_for(status, raw), latency_s=latency, status=status)
        found = _probabilities(raw, names)
        if found is None:
            self.bad_answers += 1
            return DeciderAnswer(code=DECIDER_BAD_ANSWER, latency_s=latency, status=status)
        return DeciderAnswer(probabilities=found, latency_s=latency, status=status)
