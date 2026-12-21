"""Shared fakes, fixtures and helpers for the ``test_events`` parts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment.loop import LoopEvent

_EVENTS_SRC = Path(__file__).resolve().parents[1] / "embodiment" / "events.py"


# ── real, I/O-free events-cli surfaces (never the transport) ──────────────────
events_core = pytest.importorskip(
    "events_cli.core", reason="events-cli must be installed to validate the real envelope contract"
)


# ── fakes / doubles ─────────────────────────────────────────────────────────


class _FakeResult:
    """A minimal stand-in for ``events_cli.client.PublishResult``."""

    def __init__(self, ok: bool, reason: str = "ok", connected: bool = True) -> None:
        self.ok = ok
        self.reason = reason
        self.connected = connected
        self.mid = 1


class FakeClient:
    """A fake transport: never touches a socket, records every call, scriptable.

    ``fail_from`` (1-indexed) makes every ``publish_event`` from that call
    onward return ``ok=False`` — used to simulate a broker that goes away
    mid-run. ``raises`` makes ``publish_event`` raise instead of returning.
    """

    def __init__(
        self,
        *,
        ok: bool = True,
        fail_from: Optional[int] = None,
        raises: Optional[BaseException] = None,
        reason: str = "no_conn",
    ) -> None:
        self._ok = ok
        self._fail_from = fail_from
        self._raises = raises
        self._reason = reason
        self.published: list[tuple[Any, str]] = []
        self.closed = False

    def publish_event(self, envelope: Any, topic: str, **_kw: Any) -> _FakeResult:
        self.published.append((envelope, topic))
        if self._raises is not None:
            raise self._raises
        n = len(self.published)
        ok = self._ok and (self._fail_from is None or n < self._fail_from)
        return _FakeResult(ok=ok, reason=self._reason)

    def close(self) -> None:
        self.closed = True


class RaisingCloseClient(FakeClient):
    def close(self) -> None:
        raise RuntimeError("close exploded")


def _event(kind: str = "step", detail: str = "read_file", **data: Any) -> LoopEvent:
    return LoopEvent(kind=kind, detail=detail, data=data)


def _stable(result_dict: dict[str, Any]) -> dict[str, Any]:
    """Drop the one field that legitimately varies run to run: wall-clock duration."""
    result_dict = dict(result_dict)
    stats = dict(result_dict.get("stats") or {})
    stats.pop("duration_seconds", None)
    stats.pop("started_at", None)
    result_dict["stats"] = stats
    return result_dict
