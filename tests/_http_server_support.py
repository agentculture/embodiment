"""Shared fakes, helpers and fixtures for the `test_http_server` parts (moved verbatim)."""

from __future__ import annotations

import dataclasses
import http.client
import json
import socket
import time
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest

from embodiment.bus import Bus
from embodiment.http import guard as g
from embodiment.http import server as s

MARKER_GATEWAY_KEY = "MARKER-GATEWAY-KEY-8c41d2"  # nosec B105 - a test literal


MARKER_SECRET = "MARKER-INSTALL-SECRET-1f7be3"  # nosec B105 - a test literal


MARKER_SPEECH = "MARKER-WHAT-THE-USER-SAID"


def free_port() -> int:
    """A port nothing is listening on, so the Origin can be built before binding."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Harness:
    """A running server plus the request helpers every test here uses."""

    def __init__(self, server: s.DashboardServer, port: int) -> None:
        self.server = server
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"

    def headers(self, **overrides: Optional[str]) -> dict[str, str]:
        base = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": self.origin,
            "Authorization": f"Bearer {MARKER_SECRET}",
        }
        for key, value in overrides.items():
            name = key.replace("_", "-")
            if value is None:
                base.pop(name, None)
            else:
                base[name] = value
        return base

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[bytes] = None,
        hdrs: Optional[dict[str, str]] = None,
    ) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=hdrs if hdrs is not None else {})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def open_stream(
        self, path: str = "/api/events", *, hdrs: Optional[dict[str, str]] = None
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers=hdrs if hdrs is not None else self.headers())
        return conn, conn.getresponse()


def read_stream(response: http.client.HTTPResponse, *, seconds: float = 3.0) -> str:
    """Whatever the stream emits within *seconds*. Never blocks past it."""
    chunks: list[bytes] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            line = response.fp.readline()  # type: ignore[union-attr]
        except (TimeoutError, OSError):
            break
        if not line:
            break
        chunks.append(line)
    return b"".join(chunks).decode("utf-8", "replace")


def read_until(response: http.client.HTTPResponse, needle: str, *, seconds: float = 5.0) -> str:
    """Read until *needle* appears or *seconds* elapse; return what was read."""
    buffered = ""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and needle not in buffered:
        try:
            line = response.fp.readline()  # type: ignore[union-attr]
        except (TimeoutError, OSError):
            break
        if not line:
            break
        buffered += line.decode("utf-8", "replace")
    return buffered


def build(
    *,
    dist_dir: Optional[Path] = None,
    bus: Optional[Bus] = None,
    controls: Optional[s.Controls] = None,
    redact: tuple[str, ...] = (MARKER_GATEWAY_KEY, MARKER_SECRET),
    public_hostname: Optional[str] = None,
    max_streams: int = s.DEFAULT_MAX_STREAMS,
    max_body_bytes: int = s.DEFAULT_MAX_BODY_BYTES,
    control_timeout_s: float = s.DEFAULT_CONTROL_TIMEOUT_S,
    control_workers: int = s.DEFAULT_CONTROL_WORKERS,
    assertion_verifier: Any = None,
    **config_overrides: Any,
) -> Harness:
    port = free_port()
    guard = g.Guard(
        g.GuardConfig(
            install_secret=MARKER_SECRET,
            allowed_origins=frozenset({f"http://127.0.0.1:{port}"}),
            public_hostname=public_hostname,
        ),
        assertion_verifier=assertion_verifier,
    )
    config = s.ServerConfig(
        **{
            "bind": "127.0.0.1",
            "port": port,
            "dist_dir": dist_dir,
            "redact": redact,
            "max_streams": max_streams,
            "max_body_bytes": max_body_bytes,
            "control_timeout_s": control_timeout_s,
            "control_workers": control_workers,
            "stream_poll_s": 0.05,
            "keepalive_s": 0.2,
            **config_overrides,
        }
    )
    server = s.DashboardServer(
        config=config, guard=guard, bus=bus, controls=controls or s.Controls()
    )
    server.start()
    return Harness(server, port)


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    built = tmp_path / "dist"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text("<!doctype html><title>gwen</title>", encoding="utf-8")
    (built / "assets" / "app.js").write_text("export const hello = 1;\n", encoding="utf-8")
    (built / "assets" / "app.css").write_text(":root{color:#fff}\n", encoding="utf-8")
    return built


@pytest.fixture
def harness(dist: Path) -> Iterator[Harness]:
    built = build(dist_dir=dist)
    try:
        yield built
    finally:
        built.server.shutdown(2.0)


# ── task t10: chat, speak, clip, and the stream's end at token expiry ────────

SYNTHETIC_REPLY = "SYNTHETIC-REPLY-4471"


PUBLIC_HOST = "gwen.example.org"


@dataclasses.dataclass(frozen=True)
class _Asserted(g.AssertionResult):
    """What an Access verifier reports: the guard reads ``expires_at`` defensively."""

    expires_at: Optional[float] = None


def post_json(h: Harness, path: str, payload: Any, **hdr: Optional[str]) -> tuple[int, bytes]:
    headers = h.headers(Content_Type="application/json", **hdr)
    return h.request("POST", path, body=json.dumps(payload).encode(), hdrs=headers)


# ── d6 review round: the text routes have their own pool, and a clip read is bounded ──


def _raw_clip_request(port: int, length: int) -> socket.socket:
    """Open a clip upload that declares *length* bytes and has sent none of them yet."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    head = "\r\n".join(
        [
            "POST /api/clip HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            f"Authorization: Bearer {MARKER_SECRET}",
            "Content-Type: audio/wav",
            f"Content-Length: {length}",
            "",
            "",
        ]
    )
    sock.sendall(head.encode())
    return sock


def _swallow(call: Any) -> None:
    try:
        call()
    except Exception:  # noqa: BLE001 - a background sender in a test
        pass


# ── task t6: the library and to-do read routes ───────────────────────────────

LIB_ITEM = {"id": 3, "title": "T", "kind": "recording", "created_at": "2026-10-01", "indexed": True}


LIB_PASSAGE = {
    "anchor": "p1",
    "heading": "h",
    "text": "x",
    "start_s": 0.0,
    "end_s": 1.5,
    "speaker": None,
}


LIB_HIT = {
    "item_id": 3,
    "title": "T",
    "kind": "recording",
    "created_at": "2026-10-01",
    "anchor": "p1",
    "text": "x",
    "score": 0.9,
    "start_s": None,
    "end_s": None,
}


TODO_GROUP = {
    "recording_id": "r1",
    "title": "T",
    "date": "2026-10-01",
    "items": [{"text": "call", "created": "2026-10-01"}],
}


def _lib_controls(seen: Optional[list[Any]] = None) -> s.Controls:
    def note(*args: Any) -> None:
        if seen is not None:
            seen.append(args)

    def get(item_id: int) -> Optional[dict[str, Any]]:
        note("get", item_id)
        if item_id == 3:
            return {
                "item": {**LIB_ITEM, "author": "a"},
                "passages": [LIB_PASSAGE],
            }
        return None

    def search(q: str) -> dict[str, Any]:
        note("search", q)
        return {"hits": [LIB_HIT]}

    return s.Controls(
        library_list=lambda: {"items": [LIB_ITEM]},
        library_get=get,
        library_search=search,
        todos=lambda: {"groups": [TODO_GROUP]},
        conversations=lambda: {"conversations": [CONVERSATION]},
        conversation=lambda cid: (
            {"conversation": CONVERSATION, "turns": [TURN]} if cid == "abc" else None
        ),
    )


CONVERSATION = {"id": "abc", "title": "hello", "started": 1.0, "last": 2.0, "turns": 1}


TURN = {"role": "user", "text": "hello", "ts": 1.0}


LIB_PATHS = (
    "/api/library",
    "/api/library/3",
    "/api/library/search?q=hello",
    "/api/todos",
    "/api/conversations",
    "/api/conversations/abc",
)
