"""Helpers of the device voice tests (d8): a dashboard bound to a real daemon's controls."""

from __future__ import annotations

import base64
import json
import socket
import time
from typing import Any, Callable, Optional

from embodiment.http import guard as g
from embodiment.http import server as s
from tests._http_server_support import MARKER_SECRET, free_port

#: The public hostname the Access tests use: the example node's name, never a real one.
PUBLIC_HOST = "thor"


class Dashboard:
    """A started :class:`DashboardServer` and how to reach its ear."""

    def __init__(self, server: s.DashboardServer, port: int) -> None:
        self.server = server
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"
        self.url = f"ws://127.0.0.1:{port}/api/ear"

    def connect(self, **kwargs: Any) -> Any:
        """The ear's WebSocket with the install secret as a bearer header (loopback)."""
        from websockets.sync.client import connect

        headers = kwargs.pop("headers", {"Authorization": f"Bearer {MARKER_SECRET}"})
        return connect(
            self.url, origin=self.origin, additional_headers=headers, open_timeout=5, **kwargs
        )


def dashboard(controls: s.Controls, *, verifier: Any = None) -> Dashboard:
    """A dashboard on a free loopback port, guarded by the install secret (and Access)."""
    port = free_port()
    guard = g.Guard(
        g.GuardConfig(
            install_secret=MARKER_SECRET,
            allowed_origins=frozenset({f"http://127.0.0.1:{port}", f"https://{PUBLIC_HOST}"}),
            public_hostname=PUBLIC_HOST if verifier is not None else None,
        ),
        assertion_verifier=verifier,
    )
    config = s.ServerConfig(bind="127.0.0.1", port=port, stream_poll_s=0.05, keepalive_s=0.2)
    server = s.DashboardServer(config=config, guard=guard, controls=controls)
    server.start()
    return Dashboard(server, port)


def raw_upgrade(port: int, headers: dict[str, str]) -> str:
    """Send a WebSocket upgrade by hand; return the status line the server answered."""
    lines = [
        "GET /api/ear HTTP/1.1",
        "Upgrade: websocket",
        "Connection: Upgrade",
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version: 13",
        *(f"{name}: {value}" for name, value in headers.items()),
    ]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        return sock.recv(4096).decode("latin-1").split("\r\n", 1)[0]


def append_frame(pcm: bytes) -> str:
    return json.dumps(
        {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()}
    )


def recv_type(ws: Any, kind: str, *, seconds: float = 5.0) -> Optional[dict[str, Any]]:
    """The first message of *kind* the socket receives inside *seconds*, else ``None``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            raw = ws.recv(timeout=max(0.05, deadline - time.monotonic()))
        except TimeoutError:
            return None
        payload = json.loads(raw)
        if payload.get("type") == kind:
            return payload
    return None


def wait_for(predicate: Callable[[], bool], *, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()
