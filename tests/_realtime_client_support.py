"""Shared fakes, fixtures and helpers for the ``test_realtime_client`` parts."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from websockets.asyncio.server import serve

from embodiment.realtime import client as rtc
from embodiment.realtime import wire

MARKER_KEY = "sk-planted-marker-7f3ab9-DO-NOT-LEAK"  # nosec B105 - test sentinel, not a secret


LIVE_GATEWAY = "http://localhost:8001"


# ── the fake gateway ─────────────────────────────────────────────────────────


def stt_advert(
    *, feasible: bool = True, realtime: bool = True, hosted_by: str | None = None
) -> dict[str, Any]:
    """An ``stt`` role entry shaped like `lobes/roles.py:999` ``role_payload``."""
    responsibilities = ["transcribe", "audio_input_to_text"]
    if realtime:
        responsibilities.append(wire.REALTIME_RESPONSIBILITY)
    entry: dict[str, Any] = {
        "role": "stt",
        "model": "ivrit-ai/whisper-large-v3-turbo",
        "runtime": "transformers",
        "endpoint": "http://127.0.0.1:0",
        "path": "/v1/audio/transcriptions",
        "responsibilities": responsibilities,
        "feasible": feasible,
        "ready": True,
        "loaded": True,
        "language": "he",
    }
    if hosted_by is not None:
        entry["hosted_by"] = hosted_by
    return entry


class _CapsHandler(BaseHTTPRequestHandler):
    payload: bytes = b"{}"
    status: int = 200
    #: A hostile HTTP reason phrase. `urllib` puts it straight into
    #: `HTTPError`'s message, which is how a server's text reaches a client's
    #: exception — the whole reason `describe_exception` exists.
    reason_phrase: str = ""
    seen_authorization: list[str | None] = []

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler spelling
        type(self).seen_authorization.append(self.headers.get("Authorization"))
        if self.path.split("?")[0] != "/capabilities":
            self.send_error(404)
            return
        self.send_response(type(self).status, type(self).reason_phrase or None)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(type(self).payload)))
        self.end_headers()
        self.wfile.write(type(self).payload)

    def log_message(self, *args: Any) -> None:  # silence the test log
        return


@dataclass
class Rig:
    """A fake gateway: keyless ``/capabilities`` plus a ``/v1/realtime`` socket."""

    caps_body: dict[str, Any] | str = field(default_factory=dict)
    caps_status: int = 200
    caps_reason: str = ""
    ws_reject: Callable[[Any, Any], Any] | None = None
    handler: Callable[[Any], Any] | None = None

    def __post_init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        self.raw_received: list[str] = []
        self.seen_authorization: list[str | None] = []
        self.seen_paths: list[str] = []

    # -- the HTTP half runs in a thread for the whole test ------------------
    def __enter__(self) -> "Rig":
        body = self.caps_body
        _CapsHandler.payload = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        _CapsHandler.status = self.caps_status
        _CapsHandler.reason_phrase = self.caps_reason
        _CapsHandler.seen_authorization = self.seen_authorization
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), _CapsHandler)
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        self._thread.start()
        self.http_port = self._http.server_address[1]
        return self

    def __exit__(self, *exc: object) -> None:
        self._http.shutdown()
        self._http.server_close()
        self._thread.join(timeout=5)

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    def config(self, **overrides: Any) -> rtc.RealtimeConfig:
        base: dict[str, Any] = {
            "gateway_url": self.origin,
            "api_key": MARKER_KEY,
            "discovery_deadline": 5.0,
            "handshake_deadline": 5.0,
            "close_deadline": 2.0,
        }
        base.update(overrides)
        return rtc.RealtimeConfig(**base)

    # -- the WebSocket half is per-async-block -----------------------------
    @contextlib.asynccontextmanager
    async def websocket(self):  # type: ignore[no-untyped-def]
        async def default_handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            async for raw in ws:
                self.raw_received.append(raw)
                with contextlib.suppress(Exception):
                    self.received.append(json.loads(raw))

        def process_request(connection: Any, request: Any) -> Any:
            self.seen_authorization.append(request.headers.get("Authorization"))
            self.seen_paths.append(request.path)
            if self.ws_reject is not None:
                return self.ws_reject(connection, request)
            return None

        async with serve(
            self.handler or default_handler,
            "127.0.0.1",
            0,
            process_request=process_request,
        ) as server:
            self.ws_port = server.sockets[0].getsockname()[1]
            yield server

    def ws_origin(self) -> str:
        return f"http://127.0.0.1:{self.ws_port}"


def FIXTURE(name: str) -> str:  # noqa: N802 - reads as a constant at the call site
    from pathlib import Path

    return (Path(__file__).resolve().parent / "fixtures" / "realtime" / name).read_text(
        encoding="utf-8"
    )


def capabilities(**kwargs: Any) -> dict[str, Any]:
    return {"cortex": {"role": "cortex"}, "stt": stt_advert(**kwargs)}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def codes(ears: rtc.RealtimeEars) -> list[str]:
    return [d.code for d in ears.degradations]


# ── the handshake ────────────────────────────────────────────────────────────


def _reject(status: int, body: dict[str, Any]) -> Callable[[Any, Any], Any]:
    def process(connection: Any, request: Any) -> Any:
        return connection.respond(status, json.dumps(body))

    return process


# ── the live dial ────────────────────────────────────────────────────────────


def _live_key() -> str:
    return os.environ.get("EMBODIMENT_GATEWAY_KEY") or os.environ.get("CULTURE_VLLM_API_KEY") or ""


def _gateway_up() -> bool:
    try:
        with urllib.request.urlopen(f"{LIVE_GATEWAY}/capabilities", timeout=3) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


# ── the liveness clock ───────────────────────────────────────────────────────


def _server_text_frame(text: str) -> bytes:
    """One unmasked server→client text frame (RFC 6455 §5.2)."""
    payload = text.encode("utf-8")
    header = bytearray([0x81])  # FIN + opcode 0x1 (text)
    size = len(payload)
    if size < 126:
        header.append(size)
    elif size < 65536:
        header.append(126)
        header += size.to_bytes(2, "big")
    else:
        header.append(127)
        header += size.to_bytes(8, "big")
    return bytes(header) + payload


class DeafServer:
    """A hand-rolled WebSocket peer that completes the handshake and then dies.

    It answers the HTTP upgrade itself, sends one real event, and from then on
    reads nothing and answers nothing — **including pings**. That is the failure
    a `websockets` server cannot reproduce (its protocol layer always pongs) and
    the one a voice app actually meets: a pulled cable, an expired NAT entry, a
    gateway SIGKILLed on another host. No FIN is ever sent, so only a keep-alive
    clock can notice.
    """

    GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, first_event: str) -> None:
        self.first_event = first_event
        self._server: Any = None
        self._handlers: set[Any] = set()

    async def __aenter__(self) -> "DeafServer":
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        # The handlers park forever on purpose, so they are CANCELLED rather
        # than awaited: `wait_closed()` alone waits for every connection
        # handler to finish and would hang the test for as long as the server
        # is deaf, which is the whole point of it.
        self._server.close()
        for task in list(self._handlers):
            task.cancel()
        for task in list(self._handlers):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._server.wait_closed(), timeout=5)

    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _handle(self, reader: Any, writer: Any) -> None:
        import base64 as _b64
        import hashlib

        self._handlers.add(asyncio.current_task())
        head = await reader.readuntil(b"\r\n\r\n")
        key = ""
        for line in head.decode("latin-1").split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        accept = _b64.b64encode(
            hashlib.sha1((key + self.GUID).encode()).digest()
        ).decode()  # nosec B324 - RFC 6455 requires SHA-1 here; not a security hash
        writer.write(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            + f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode()
        )
        writer.write(_server_text_frame(self.first_event))
        await writer.drain()
        # And now: nothing. No reads, no pongs, no close. Forever.
        await asyncio.sleep(60)


# ── the close report tells the truth by itself ───────────────────────────────


class _RaisingSocket:
    """A socket whose ``close()`` raises. Injected, because the natural trigger
    does not reach that handler — see ``TestACloseThatFailedSaysSo``."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.latency = 0.0

    async def close(self) -> None:
        raise self.error
