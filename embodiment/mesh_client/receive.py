"""embodiment.mesh_client.receive — the registered session and inbound delivery of
:class:`embodiment.mesh_client.MeshClient`, as a mixin (split out of it;
``MeshClient`` inherits it, so every method keeps its name and behaviour).

The wire, as agentirc answers it (read from ``agentirc/client.py`` and
``agentirc/protocol.py``, not guessed):

* **Servers visible.** agentirc has no ``LINKS``. What it does answer is
  ``WHO #channel``: each ``352`` carries the member's server name (a federated
  member's real peer server, not this one). :meth:`MeshClient.servers` is the
  server named in ``001``'s prefix plus every server in the latest completed
  ``WHO`` of each joined channel, refreshed when someone joins, parts or quits.
  It is the servers *visible on this connection's channels*, not the topology.
"""

from __future__ import annotations

import asyncio
import re
from typing import Callable, Optional

from embodiment.mesh_client.values import (
    _QUIET_ENDINGS,
    _THREAD_PREFIX_RE,
    _THREAD_TAG,
    IrcLine,
    MeshMessage,
    _unsent_messages,
)
from embodiment.mesh_client.wire import _Dropped, _raise_if_pump_ended, parse_line
from embodiment.safe_reason import describe_exception


class _MeshReceive:
    """The welcome, the registered run, the pump, the reader and ``_deliver``."""

    def _on_welcome(self, msg: IrcLine) -> None:
        """001: registered. Counted (a second one is a reconnect); the streak resets."""
        with self._lock:
            self._server_name = msg.prefix
            self._counts["registrations"] += 1
            if self._counts["registrations"] > 1:
                self._counts["reconnects"] += 1
            self._streak.clear()
            if self._state != "closed":
                self._state = "registered"

    async def _run_registered(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        outbox: asyncio.Queue[str] = asyncio.Queue()
        self._outbox = outbox
        wake = asyncio.Event()
        self._presence_wake = wake  # before the first line, so no change falls between
        self._presence_unsupported = False
        writer.write(f"MODE {self._config.nick} +A\r\n".encode())
        writer.write((self._presence_line() + "\r\n").encode("utf-8"))
        self._count("presence_sent")
        for channel in self._config.channels:
            writer.write(f"JOIN {channel}\r\n".encode())
        await writer.drain()
        pump = asyncio.ensure_future(self._pump(outbox, writer))
        beat = asyncio.ensure_future(self._beat(outbox, wake))
        try:
            await self._read_registered(reader, writer, pump)
        finally:
            self._presence_wake = None
            beat.cancel()
            try:
                await beat
            except _QUIET_ENDINGS:
                pass
            self._outbox = None
            left = _unsent_messages(outbox)
            if left:
                self._count("dropped_sends", left)
            pump.cancel()
            try:
                await pump
            except _QUIET_ENDINGS:
                pass

    async def _pump(self, outbox: "asyncio.Queue[str]", writer: asyncio.StreamWriter) -> None:
        """Write queued lines. A message line taken off the queue is counted exactly once:
        ``sent`` when its drain completes, ``dropped_sends`` when a failed or cancelled
        drain ends the pump with it in flight (teardown counts only what is still queued;
        review of #119, lesson 3)."""
        while True:
            line = await outbox.get()
            counted = line.startswith(("PRIVMSG", "THREAD"))
            presence = line.startswith("PRESENCE ")
            try:
                writer.write((line + "\r\n").encode("utf-8"))
                await writer.drain()
            except BaseException:
                if counted:
                    self._count("dropped_sends")
                raise
            if counted:
                self._count("sent")
            elif presence:
                self._count("presence_sent")

    async def _read_registered(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        pump: "asyncio.Future[None]",
    ) -> None:
        cfg = self._config
        ping_pending = False
        while True:
            _raise_if_pump_ended(pump)
            timeout = cfg.ping_timeout if ping_pending else cfg.ping_interval
            raw = await self._readline(reader, timeout)
            if raw is None:
                if ping_pending:
                    raise _Dropped("connection-dropped", "liveness bound exceeded")
                writer.write(b"PING :embodiment\r\n")
                await writer.drain()
                ping_pending = True
                continue
            ping_pending = False
            msg = parse_line(raw)
            if msg is None:
                continue
            if msg.command == "433":
                raise _Dropped("nick-taken", "433 ERR_NICKNAMEINUSE")
            self._handle_common(msg, writer)

    def _handle_common(self, msg: IrcLine, writer: asyncio.StreamWriter) -> None:
        own = self._config.nick.casefold()
        command = msg.command
        if command == "PING":
            token = msg.params[-1] if msg.params else ""
            writer.write(f"PONG :{token}\r\n".encode("utf-8"))
            return
        if command in ("PART", "QUIT"):
            if msg.nick.casefold() != own:
                self._rewho_joined(writer)
            return
        # command -> (the fewest params it needs, its handler)
        handlers: dict[str, tuple[int, Callable[[], None]]] = {
            "CAP": (3, lambda: self._on_cap(msg)),
            "JOIN": (1, lambda: self._on_join(msg, writer, own)),
            "352": (5, lambda: self._on_who_reply(msg)),
            "315": (2, lambda: self._on_who_end(msg)),
            "PRIVMSG": (2, lambda: self._deliver(msg)),
            "421": (2, lambda: self._on_unknown_command(msg)),
            "501": (1, lambda: self._record_once("mesh-mode-refused", "501")),
        }
        entry = handlers.get(command)
        if entry is not None and len(msg.params) >= entry[0]:
            entry[1]()

    def _on_unknown_command(self, msg: IrcLine) -> None:
        if msg.params[1].upper() == "PRESENCE":
            self._presence_unsupported = True  # this connection publishes no more
            self._record_once("mesh-presence-unsupported", "421 PRESENCE")

    def _on_cap(self, msg: IrcLine) -> None:
        if msg.params[1].upper() == "ACK" and "message-tags" in msg.params[2].split():
            with self._lock:
                self._message_tags = True

    def _on_join(self, msg: IrcLine, writer: asyncio.StreamWriter, own: str) -> None:
        channel = msg.params[0]
        if channel.casefold() not in self._allowed:
            return
        if msg.nick.casefold() == own:
            with self._lock:
                self._joined.add(self._allowed[channel.casefold()])
        writer.write(f"WHO {channel}\r\n".encode("utf-8"))

    def _rewho_joined(self, writer: asyncio.StreamWriter) -> None:
        with self._lock:
            joined = sorted(self._joined)
        for channel in joined:
            writer.write(f"WHO {channel}\r\n".encode("utf-8"))

    def _on_who_reply(self, msg: IrcLine) -> None:
        key = msg.params[1].casefold()
        with self._lock:
            self._who_pending.setdefault(key, set()).add(msg.params[4])

    def _on_who_end(self, msg: IrcLine) -> None:
        key = msg.params[1].casefold()
        with self._lock:
            self._who_done[key] = frozenset(self._who_pending.pop(key, set()))

    def _deliver(self, msg: IrcLine) -> None:
        own = self._config.nick
        sender = msg.nick
        if not sender or sender.casefold() == own.casefold():
            return
        target, text = msg.params[0], msg.params[1]
        if target.startswith("#"):
            name = self._allowed.get(target.casefold())
            if name is None:
                return
            channel: Optional[str] = name
            direct = False
        elif target.casefold() == own.casefold():
            channel, direct = None, True
        else:
            return
        self._count("received")
        thread = msg.tags.get(_THREAD_TAG, "")
        prefixed = _THREAD_PREFIX_RE.match(text)
        if prefixed and (not thread or prefixed.group(1) == thread):
            thread = prefixed.group(1)
            text = prefixed.group(2)
        mention = direct or bool(
            re.search(rf"(?<![\w-]){re.escape(own)}(?![\w-])", text, re.IGNORECASE)
        )
        addressed = direct or bool(
            re.match(rf"\s*(?:@{re.escape(own)}\b|{re.escape(own)}\s*[:,])", text, re.IGNORECASE)
        )
        message = MeshMessage(
            sender=sender,
            target=target,
            text=text,
            channel=channel,
            direct=direct,
            mention=mention,
            addressed=addressed,
            msgid=msg.tags.get("msgid", ""),
            server_time=msg.tags.get("time", ""),
            thread=thread,
        )
        callback = self._on_message
        if callback is None:
            return
        try:
            callback(message)
        except Exception as exc:  # noqa: BLE001  # a consumer's fault is a record
            self._record("mesh-callback-failed", describe_exception(exc))
            return
        self._count("delivered")
