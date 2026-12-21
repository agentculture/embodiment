"""Shared fakes, fixtures and helpers for the ``test_audio_remote`` parts."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from embodiment.audio import remote as rt

FIXTURES = Path(__file__).parent / "fixtures" / "realtime"


MARKER_SECRET = "sk-planted-marker-7f3ab9-DO-NOT-LEAK"  # nosec B105 - test sentinel, not a secret


DEFAULT_SECRET = "s3cr3t-test-only"  # nosec B105 - test sentinel, not a real secret


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _load_fixture_lines() -> list[dict[str, Any]]:
    text = (FIXTURES / "inbound_audio_append.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


async def _connect(port: int, *, timeout: float = 5.0) -> Any:
    """A bare WebSocket connect. No secret anywhere on the URL — never has one."""
    from websockets.asyncio.client import connect as ws_connect

    url = f"ws://127.0.0.1:{port}/v1/realtime"
    return await asyncio.wait_for(ws_connect(url, open_timeout=timeout), timeout=timeout)


async def _connect_with_url_secret(port: int, secret: str, *, timeout: float = 5.0) -> Any:
    """A connect carrying ``?secret=...`` — only ever used to prove it is ignored."""
    from websockets.asyncio.client import connect as ws_connect

    url = f"ws://127.0.0.1:{port}/v1/realtime?secret={secret}"
    return await asyncio.wait_for(ws_connect(url, open_timeout=timeout), timeout=timeout)


async def _authed_connect(port: int, secret: str, *, timeout: float = 5.0) -> Any:
    """Connect, then send the one first-message auth event."""
    ws = await _connect(port, timeout=timeout)
    await ws.send(json.dumps({"type": "auth", "secret": secret}))
    return ws


async def _retry_authed_connect(
    port: int, secret: str, *, attempts: int = 40, interval: float = 0.1
) -> Any:
    """Retry an authenticated connect past a transient "busy" refusal.

    The staleness backstop (round 4 finding 1) only reclaims an abandoned
    pending claim lazily, INSIDE a later connection's own attempt — there is
    no background timer — so proving it works means retrying the connect
    itself, not polling a status field.
    """
    from websockets.exceptions import InvalidStatus

    last: Exception | None = None
    for _ in range(attempts):
        try:
            return await _authed_connect(port, secret)
        except InvalidStatus as exc:
            last = exc
            await asyncio.sleep(interval)
    assert last is not None
    raise last


async def _wait_until(predicate: Any, *, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


def _endpoint(**overrides: Any) -> rt.RemoteEndpoint:
    kwargs: dict[str, Any] = {"secret": DEFAULT_SECRET, "host": "127.0.0.1", "port": 0}
    kwargs.update(overrides)
    return rt.RemoteEndpoint(**kwargs)


class _FakeClock:
    """A manually-advanced monotonic clock (round 6).

    Injected as ``RemoteEndpoint(clock=...)`` so the staleness backstop's
    TIMING claim can be proven with zero real time elapsed — no sleeping,
    so nothing here can be flaky under a loaded scheduler the way racing a
    real wall clock against a real socket abort was (see the round 6 note
    at the top of this file)."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = start

    def __call__(self) -> float:
        return self._t

    def advance(self, seconds: float) -> None:
        self._t += seconds


class _FakeConnection:
    """Just enough of a ``ServerConnection`` for ``_process_request`` /
    ``_process_response`` to run against directly — no real socket, no real
    handshake. ``respond`` mirrors the real method's signature closely
    enough to prove nothing there raises; its return value is never a real
    HTTP response object, so it is never sent anywhere."""

    def __init__(self, state: Any) -> None:
        self.state = state

    def respond(self, status: int, text: str) -> tuple[int, str]:
        return (status, text)


class _FakeRequest:
    """Just enough of a ``Request`` for ``_process_request``'s query-string
    parsing to run against — no query parameters, the common case."""

    path = "/v1/realtime"


def _abort_handshake_after_request(host: str, port: int) -> None:
    """A raw socket that completes the HTTP upgrade REQUEST bytes, then aborts
    before ever reading the ``101`` response — round 4 finding 1's attack.

    ``process_request`` runs (and approves — the request is a well-formed
    upgrade) the instant the server finishes parsing these headers, well
    before this function returns; the abortive close (``SO_LINGER`` with a
    zero timeout, forcing an RST rather than a graceful FIN) is what makes
    the server's transport notice ``connection_lost`` promptly rather than
    sitting on a socket it might still believe it can write the response to.
    Blocking, stdlib-only, run off the event loop via ``asyncio.to_thread``.
    """
    import base64
    import os
    import socket
    import struct

    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        "GET /v1/realtime HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "\r\n"
    )
    sock = socket.create_connection((host, port), timeout=5.0)
    try:
        sock.sendall(request.encode("ascii"))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    finally:
        sock.close()
