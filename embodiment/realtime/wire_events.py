"""The decoded server events of the lobes ``/v1/realtime`` wire.

Moved out of :mod:`embodiment.realtime.wire` (which re-exports every name
here and still holds the codec) to keep that module under the line cap.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

# ── the decoded server events ────────────────────────────────────────────────


@dataclass(frozen=True)
class ServerEvent:
    """The base every decoded event shares: who, which, when.

    ``session_id``/``event_id`` are empty and ``timestamp_ms`` is ``None`` when
    the frame omitted them or typed them wrongly — an absent value, never a
    fabricated zero that would read as "the start of the session".
    """

    session_id: str = ""
    event_id: str = ""
    timestamp_ms: int | None = None


@dataclass(frozen=True)
class SessionCreated(ServerEvent):
    """The handshake succeeded and the server states the effective config."""

    config: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionUpdated(ServerEvent):
    """The echo of what a session update actually changed — only that."""

    applied: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionClosed(ServerEvent):
    """The server ended the session, and says why."""

    reason: str = ""


@dataclass(frozen=True)
class SpeechStarted(ServerEvent):
    """A VAD onset. ``at_ms`` is 32 ms-quantised audio-stream time — a
    different clock from ``timestamp_ms``, which is the server's process
    clock. Never mix them."""

    item_id: str = ""
    at_ms: int | None = None


@dataclass(frozen=True)
class SpeechStopped(ServerEvent):
    """A committed turn boundary.

    ``reason`` is ``"silence"`` (the VAD's own confirmation) or ``"max_turn"``
    (the force-commit on a stream that never falls silent). The second is an
    ordinary boundary, not an error: the turn goes on to be transcribed
    exactly like any other.
    """

    item_id: str = ""
    at_ms: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class TranscriptionCompleted(ServerEvent):
    """The committed turn's text.

    The one event that carries speech. Its ``__repr__`` deliberately does not
    — see the module docstring.
    """

    item_id: str = ""
    text: str = ""

    def __repr__(self) -> str:
        return (
            f"TranscriptionCompleted(session_id={self.session_id!r}, "
            f"item_id={self.item_id!r}, chars={len(self.text)})"
        )


@dataclass(frozen=True)
class ServerError(ServerEvent):
    """A named server-side failure. ``code`` is the contract; ``message`` is
    free text where a sub-reason is named, and is never parsed here."""

    code: str = ""
    message: str = ""
    item_id: str = ""


@dataclass(frozen=True)
class UnknownEvent(ServerEvent):
    """A well-formed event this client does not consume.

    Not an error. An ears-only session should never see the conversation
    surface's events at all, so one arriving means the server is doing
    something this client was not built for — which is worth handing to the
    host intact, not worth raising over.
    """

    event_type: str = ""
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MalformedEvent(ServerEvent):
    """A frame that was not a JSON object. ``reason`` is a category, never the
    frame's own bytes."""

    reason: str = ""
