"""A fake push sender for the push tests: records each call, answers a status, no network."""

from __future__ import annotations

from typing import Any


class FakeSender:
    def __init__(self, default_status: int = 201) -> None:
        self.calls: list[tuple[dict[str, Any], str, str, str]] = []
        self.default_status = default_status

    def __call__(self, info: Any, payload: str, subject: str, urgency: str) -> int:
        self.calls.append((info, payload, subject, urgency))
        return self.default_status
