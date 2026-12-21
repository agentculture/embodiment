"""Shared fakes, fixtures and helpers for the ``test_mesh_client`` parts."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Callable, Optional

import pytest

from embodiment.mesh_client import MeshClient, MeshConfig, MeshMessage

WAIT = 5.0


def wait_for(predicate: Callable[[], object], timeout: float = WAIT) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached in time")


class FakeIrcd:
    """A scriptable agentirc stand-in: registration, CAP, JOIN, WHO, PING, THREAD."""

    def __init__(self, name: str = "spark") -> None:
        self.name = name
        self.lines: list[str] = []
        self.connections = 0
        self.nick_reply: Optional[str] = None  # "433" / "432" to refuse NICK
        self.ack_caps = True
        self.answer_ping = True
        self.send_welcome = True
        self.who_members: dict[str, list[tuple[str, str]]] = {}  # chan -> [(nick, server)]
        # SASL, as agentirc 9.14 answers it (docs/accounts.md): None = no account system
        self.sasl_secret: Optional[str] = None  # the secret that logs in as the nick
        self.offer_sasl = True
        self.sasl_numeric = ""  # force a numeric instead of checking ("906", "908", ...)
        self.ls_lines = 1  # CAP LS split over this many lines
        self.payloads: list[str] = []
        self._writers: list[asyncio.StreamWriter] = []
        self._loop = asyncio.new_event_loop()
        self._server: Optional[asyncio.base_events.Server] = None
        self._port = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(WAIT)

    # ── plumbing ────────────────────────────────────────────────────────────
    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)

        async def boot() -> None:
            self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
            self._port = self._server.sockets[0].getsockname()[1]
            self._ready.set()

        self._loop.run_until_complete(boot())
        self._loop.run_forever()

    @property
    def port(self) -> int:
        return self._port

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        nick = ""
        negotiating = False
        held = False
        chunks: list[str] = []

        def out(line: str) -> None:
            writer.write((line + "\r\n").encode())

        def welcome() -> None:
            out(f":{self.name} 001 {nick} :Welcome to {self.name} IRC Network")

        def check_payload() -> bool:
            import base64 as b64

            self.payloads.append("".join(chunks))
            try:
                _, authcid, secret = b64.b64decode("".join(chunks)).decode().split("\0")
            except ValueError:
                return False
            return authcid == nick and secret == self.sasl_secret

        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode().rstrip("\r\n")
                self.lines.append(line)
                parts = line.split(" ")
                cmd = parts[0].upper()
                if cmd == "CAP" and len(parts) > 1 and parts[1] == "LS":
                    negotiating = True
                    caps = ["agentirc.io/bot", "message-tags"]
                    if self.offer_sasl:
                        caps.append("sasl=PLAIN")
                    for i in range(self.ls_lines - 1):
                        out(f":{self.name} CAP * LS * :{caps[i % len(caps)]}")
                    out(f":{self.name} CAP * LS :{' '.join(caps)}")
                elif cmd == "CAP" and len(parts) > 1 and parts[1] == "REQ":
                    asked = line.split(":", 1)[1] if ":" in line else ""
                    verdict = "ACK" if self.ack_caps else "NAK"
                    out(f":{self.name} CAP * {verdict} :{asked}")
                elif cmd == "CAP" and len(parts) > 1 and parts[1] == "END":
                    negotiating = False
                    if held and nick:
                        held = False
                        welcome()
                elif cmd == "AUTHENTICATE":
                    arg = parts[1] if len(parts) > 1 else ""
                    if arg == "PLAIN":
                        if self.sasl_numeric:
                            out(f":{self.name} {self.sasl_numeric} {nick} :refused")
                            if self.sasl_numeric != "906":
                                out("ERROR :Closing Link")
                                await writer.drain()
                                break
                        else:
                            out("AUTHENTICATE +")
                    elif arg == "+" or len(arg) < 400:
                        if arg != "+":
                            chunks.append(arg)
                        if check_payload():
                            out(f":{self.name} 900 {nick} {nick}!gwen@127.0.0.1 {nick} :logged in")
                            out(f":{self.name} 903 {nick} :SASL authentication successful")
                        else:
                            out(f":{self.name} 904 {nick} :SASL authentication failed")
                            out("ERROR :Closing Link")
                            await writer.drain()
                            break
                    else:
                        chunks.append(arg)
                elif cmd == "NICK":
                    nick = parts[1]
                    if self.nick_reply:
                        out(f":{self.name} {self.nick_reply} * {nick} :refused")
                        nick = ""
                elif cmd == "USER" and nick and self.send_welcome:
                    if negotiating:
                        held = True  # agentirc 9.14: no 001 until CAP END after CAP LS
                    elif self.sasl_secret is not None and not chunks:
                        out(f":{self.name} 904 {nick} :nick reserved")  # an account nick
                        out("ERROR :Closing Link")
                        await writer.drain()
                        break
                    else:
                        welcome()
                elif cmd == "JOIN":
                    out(f":{nick}!gwen@127.0.0.1 JOIN {parts[1]}")
                elif cmd == "WHO":
                    chan = parts[1]
                    for member, server in self.who_members.get(chan, [(nick, self.name)]):
                        out(f":{self.name} 352 {nick} {chan} u 127.0.0.1 {server} {member} H :0 x")
                    out(f":{self.name} 315 {nick} {chan} :End of WHO list")
                elif cmd == "PING" and self.answer_ping:
                    token = line.split(" ", 1)[1] if " " in line else ""
                    out(f":{self.name} PONG {self.name} {token}")
                elif cmd == "QUIT":
                    break
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    def call(self, fn: Callable[[], object]) -> None:
        done = threading.Event()

        def run() -> None:
            try:
                fn()
            finally:
                done.set()

        self._loop.call_soon_threadsafe(run)
        done.wait(WAIT)

    def push(self, line: str) -> None:
        def go() -> None:
            for w in self._writers:
                if not w.is_closing():
                    w.write((line + "\r\n").encode())

        self.call(go)

    def drop_all(self) -> None:
        def go() -> None:
            for w in self._writers:
                w.close()
            self._writers.clear()

        self.call(go)

    def sent(self, prefix: str) -> list[str]:
        return [line for line in list(self.lines) if line.startswith(prefix)]

    def stop(self) -> None:
        def go() -> None:
            if self._server is not None:
                self._server.close()
            for w in self._writers:
                w.close()

        self.call(go)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(WAIT)


@pytest.fixture
def ircd():
    server = FakeIrcd()
    yield server
    server.stop()


def make_config(ircd: FakeIrcd, **overrides) -> MeshConfig:
    base = dict(
        enabled=True,
        nick="spark-gwen",
        host="127.0.0.1",
        port=ircd.port,
        channels=("#general",),
        connect_deadline=1.0,
        register_deadline=1.0,
        backoff_initial=0.05,
        backoff_max=0.2,
        ping_interval=5.0,
        ping_timeout=5.0,
    )
    base.update(overrides)
    return MeshConfig(**base)


@pytest.fixture
def started():
    clients: list[MeshClient] = []

    def start(config: MeshConfig, on_message=None) -> MeshClient:
        client = MeshClient(config, on_message=on_message)
        clients.append(client)
        client.start()
        return client

    yield start
    for client in clients:
        client.close(2.0)


# ── inbound ─────────────────────────────────────────────────────────────────


def _inbound(ircd, started, **cfg):
    got: list[MeshMessage] = []
    client = started(make_config(ircd, **cfg), on_message=got.append)
    wait_for(lambda: client.status()["state"] == "registered")
    wait_for(lambda: "#general" in client.status()["joined"])
    return client, got


# ── a line in flight is counted once, whatever ends the pump (review of #119) ──


class _Writer:
    def __init__(self, drain: Any) -> None:
        self.written: list[bytes] = []
        self._drain = drain

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        await self._drain()


def _pump_once(client: MeshClient, drain: Any, *, cancel: bool = False) -> None:
    async def run() -> None:
        outbox: "asyncio.Queue[str]" = asyncio.Queue()
        outbox.put_nowait("PRIVMSG #general :hello")
        task = asyncio.ensure_future(client._pump(outbox, _Writer(drain)))
        if cancel:
            await asyncio.sleep(0.05)
            task.cancel()
        with pytest.raises((ConnectionResetError, asyncio.CancelledError)):
            await task

    asyncio.run(run())


# ── presence (embodiment#121, culture protocol/extensions/presence.md) ──────


def _presences(ircd: FakeIrcd) -> list[dict[str, Any]]:
    import json

    return [json.loads(line.split(" :", 1)[1]) for line in ircd.sent("PRESENCE ")]


class _Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.states: list[str] = []
        self.fail = fail

    def set_presence(self, state: str) -> bool:
        self.states.append(state)
        if self.fail:
            raise RuntimeError("boom")
        return True


# ── SASL PLAIN (embodiment#121 part 2; agentirc 9.14 docs/accounts.md) ─────────

SECRET = "s3cret-for-tests-0123456789abcdef"
