"""The /api/ear relay against a dead, a stalled or a late browser (review of PR 140).

A phone that leaves the network with no FIN, or a browser that stops reading, must end the
relay and release the lease within a bounded time, and the server's shutdown must not hang
on it. Short constants stand in for the 20 s keepalive and the 10 s send bound.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from embodiment.daemon import device_voice as dv
from embodiment.http import server as s
from embodiment.http.server import ear as ear_module
from tests._device_voice_support import dashboard, wait_for
from tests._http_server_support import MARKER_SECRET

FLOOD_MESSAGE = json.dumps({"type": "response.audio.delta", "delta": "A" * 65536})


class FakeEndpoint:
    """A loopback WebSocket server speaking the endpoint's first exchange, then quiet or a flood."""

    def __init__(self, *, flood: bool) -> None:
        from websockets.sync.server import serve

        self.flood = flood
        self.server = serve(self._handle, "127.0.0.1", 0)
        self.bound_port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _handle(self, conn: Any) -> None:
        conn.recv(timeout=5)
        conn.send(json.dumps({"type": "session.created"}))
        try:
            while self.flood:
                conn.send(FLOOD_MESSAGE)
            for _ in conn:
                pass
        except Exception:  # noqa: BLE001  # the relay went away
            return

    def close(self) -> None:
        self.server.shutdown()


def browser_that_never_answers(port: int) -> socket.socket:
    """Upgrade, read the 101, then neither read nor answer a ping again."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    request = (
        "GET /api/ear HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Origin: http://127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {MARKER_SECRET}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(request.encode("ascii"))
    head = b""
    while b"\r\n\r\n" not in head:
        head += sock.recv(1)
    assert b" 101 " in head.split(b"\r\n", 1)[0], head
    return sock


@pytest.fixture
def rig(request: pytest.FixtureRequest) -> Iterator[Any]:
    endpoint = FakeEndpoint(flood=request.param)
    released: list[Any] = []

    def opener() -> dict[str, Any]:
        lease = dv.DeviceEarLease(
            SimpleNamespace(bound_port=endpoint.bound_port), "x", released.append
        )
        return {"ok": True, "lease": lease}

    board = dashboard(s.Controls(device_ear=opener))
    yield board, released
    board.server.shutdown(1.0)
    endpoint.close()


@pytest.mark.parametrize("rig", [False], indirect=True)
def test_a_silent_browser_ends_the_relay_by_keepalive(rig: Any, monkeypatch: Any) -> None:
    board, released = rig
    monkeypatch.setattr(ear_module, "EAR_PING_INTERVAL_S", 0.3)
    monkeypatch.setattr(ear_module, "EAR_PING_TIMEOUT_S", 0.3)
    browser = browser_that_never_answers(board.port)
    try:
        assert wait_for(lambda: len(released) == 1, seconds=5.0)
    finally:
        browser.close()


@pytest.mark.parametrize("rig", [True], indirect=True)
def test_a_browser_that_stops_reading_ends_the_relay_and_shutdown_is_bounded(
    rig: Any, monkeypatch: Any
) -> None:
    board, released = rig
    monkeypatch.setattr(ear_module, "EAR_PING_INTERVAL_S", 60.0)  # only the send bound acts
    monkeypatch.setattr(ear_module, "EAR_SEND_TIMEOUT_S", 0.5)
    monkeypatch.setattr(ear_module, "EAR_CLOSE_TIMEOUT_S", 0.5)
    browser = browser_that_never_answers(board.port)
    try:
        assert wait_for(lambda: len(released) == 1, seconds=8.0)
        started = time.monotonic()
        board.server.shutdown(2.0)
        assert time.monotonic() - started < 3.0
    finally:
        browser.close()


@pytest.mark.parametrize("rig", [False], indirect=True)
def test_a_relay_set_up_while_the_server_stops_is_closed_at_once(rig: Any) -> None:
    board, released = rig
    board.server._stopping.set()  # shutdown has begun and taken its list
    browser = browser_that_never_answers(board.port)
    try:
        assert wait_for(lambda: len(released) == 1, seconds=5.0)
    finally:
        browser.close()
