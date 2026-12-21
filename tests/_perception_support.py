"""Shared fakes and helpers of the perception tests (split from test_perception.py)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import embodiment.perception as perception
from embodiment.contract import ModelResponse
from embodiment.perception import PerceptionDegradation

# ── fakes ─────────────────────────────────────────────────────────────────────


class _FakeInterpret:
    """An injected model seam stand-in: records what it saw, plays back a
    scripted response or raises a scripted exception."""

    def __init__(self, responses=None, raises: BaseException | None = None):
        self.responses = list(responses or [])
        self.raises = raises
        self.calls: list[str] = []

    def __call__(self, text: str):
        self.calls.append(text)
        if self.raises is not None:
            raise self.raises
        return self.responses.pop(0) if self.responses else ModelResponse(content="{}")


def _clean_response(**overrides) -> ModelResponse:
    payload = {
        "interpretation": "fix the null-deref bug",
        "confidence": 0.8,
        "task_type": "bugfix",
        "omissions": ["which file"],
        "ack": "on it — hunting the null-deref",
    }
    payload.update(overrides)
    return ModelResponse(content=json.dumps(payload), prompt_tokens=120, completion_tokens=40)


class _Sink:
    """A degradation sink: records every PerceptionDegradation it is handed."""

    def __init__(self, raises: BaseException | None = None):
        self.raises = raises
        self.seen: list[PerceptionDegradation] = []

    def __call__(self, degradation: PerceptionDegradation) -> None:
        self.seen.append(degradation)
        if self.raises is not None:
            raise self.raises

    @property
    def codes(self) -> list[str]:
        return [record.code for record in self.seen]


def _fenced(payload: str, *, tag: str = "json", close: bool = True) -> str:
    """Wrap *payload* in a markdown code fence the way an instruct model does."""
    closing = "\n```" if close else ""
    return f"```{tag}\n{payload}{closing}"


#: The payload the senses model (``coolthor/gemma-4-12B-it-NVFP4A16``) actually
#: returned on the first live contact with this seam, transcribed from
#: embodiment#15 — fence, keys, ``confidence: 0.7`` and all. The issue body
#: elides two spans with ``...`` (the tail of ``interpretation`` and the rest of
#: ``omissions``); those two spans are filled in here with plausible text. Every
#: structural feature the test turns on — the ```` ```json ```` opening fence,
#: the closing fence, the five keys and their types — is the model's own.
LIVE_FENCED_PAYLOAD = _fenced(
    json.dumps(
        {
            "interpretation": (
                "The user is asking if a specific entity, 'the fig', requires water"
            ),
            "confidence": 0.7,
            "task_type": "query",
            "omissions": [
                "Context of what 'the fig' refers to",
                "The current moisture reading",
            ],
            "ack": "I understand you are asking about the status of 'the fig'.",
        },
        indent=2,
    )
)


# ── 2b. structural enforcement, read off the module's own AST ────────────────

_SOURCE = Path(perception.__file__).read_text(encoding="utf-8")


_TREE = ast.parse(_SOURCE)


_CALLS = [node for node in ast.walk(_TREE) if isinstance(node, ast.Call)]


def _calls_to(name: str) -> list[ast.Call]:
    return [call for call in _CALLS if ast.unparse(call.func) == name]
