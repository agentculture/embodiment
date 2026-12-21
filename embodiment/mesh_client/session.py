"""embodiment.mesh_client.session — the connection loop and registration of
:class:`embodiment.mesh_client.MeshClient`, as a mixin (split out of it;
``MeshClient`` inherits it, so every method keeps its name and behaviour).

The wire, as agentirc answers it (read from ``agentirc/client.py`` and
``agentirc/protocol.py``, not guessed):

* **Nick.** agentirc refuses any nick that does not start with
  ``<servername>-`` and reserves ``system-``, both with ``432``
  (ERR_ERRONEUSNICKNAME); a nick already held gets ``433``
  (ERR_NICKNAMEINUSE). The nick comes from :class:`MeshConfig` only — never
  from a model name. ``433`` records ``mesh-nick-taken`` and ``432`` records
  ``mesh-nick-refused``; either way the client sends nothing more and stays
  off until the daemon restarts. A ghost of Gwen's own previous connection that
  the server has not yet reaped also answers ``433`` — that is reported as a
  taken nick too, because the client cannot tell the two apart.
* **Capabilities.** agentirc advertises ``message-tags`` (and its bot cap). The
  client requests ``message-tags`` at registration so delivered PRIVMSGs carry
  ``msgid``, ``time`` and, inside a thread, ``agentirc.io/thread``. Registration
  is not gated on ``CAP END`` there; the client sends it anyway.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from embodiment.mesh_client.values import (
    _QUIET_ENDINGS,
    _SASL_PERMANENT,
    _TERMINAL,
    MAX_LINE_BYTES,
    IrcLine,
    _utc_now,
)
from embodiment.mesh_client.wire import _Dropped, parse_line
from embodiment.safe_reason import describe_exception


class _MeshSession:
    """``_main``, ``_session``, the opening lines, registration and teardown."""

    # ── the loop thread ────────────────────────────────────────────────────
    async def _main(self) -> None:
        stop = self._stop
        assert stop is not None  # nosec B101 - set by start()
        attempt = 0
        while not stop.is_set():
            outcome = await self._session()
            if outcome in _TERMINAL:
                return
            if outcome == "registered":
                attempt = 0
            delay = self._config.backoff(attempt)
            attempt += 1
            self._set_state("backoff")
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
            self._set_state("connecting")

    async def _session(self) -> str:
        """One connection, start to end. Returns how it ended."""
        cfg = self._config
        stop = self._stop
        assert stop is not None  # nosec B101 - set by start()
        self._count("connect_attempts")
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(cfg.host, cfg.port, limit=MAX_LINE_BYTES * 8),
                timeout=cfg.connect_deadline,
            )
        except OSError as exc:  # TimeoutError and ConnectionError are OSErrors
            self._record("mesh-connect-failed", describe_exception(exc), streak=True)
            return "failed"
        self._writer = writer
        registered = False
        try:
            self._open(writer)
            await writer.drain()
            await self._register(reader, writer)
            registered = True
            await self._run_registered(reader, writer)
            return "stopped"
        except _Dropped as drop:
            return self._dropped(drop, registered)
        except (OSError, ValueError, asyncio.IncompleteReadError) as exc:
            code = "mesh-connection-dropped" if registered else "mesh-connect-failed"
            self._record(code, describe_exception(exc), streak=not registered)
            return "registered" if registered else "failed"
        finally:
            await self._teardown(writer, quit_first=registered and stop.is_set())

    def _open(self, writer: asyncio.StreamWriter) -> None:
        """The opening lines. With a secret, IRCv3 negotiation: the server holds 001
        until CAP END (agentirc 9.14). Without one, byte-identical to before SASL."""
        cfg = self._config
        if cfg.sasl_secret:
            self._sasl_phase, self._sasl_caps = "ls", []
            with self._lock:
                if self._sasl != "refused":
                    self._sasl = "pending"
            writer.write(b"CAP LS 302\r\n")
            writer.write(f"NICK {cfg.nick}\r\n".encode())
            writer.write(b"USER gwen 0 * :Gwen\r\n")
            return
        writer.write(b"CAP REQ :message-tags\r\n")
        writer.write(f"NICK {cfg.nick}\r\n".encode())
        writer.write(b"USER gwen 0 * :Gwen\r\n")
        writer.write(b"CAP END\r\n")

    def _dropped(self, drop: "_Dropped", registered: bool) -> str:
        """How a session that raised ``_Dropped`` ended: terminal codes stop the lane."""
        if drop.code not in _TERMINAL:
            self._record(f"mesh-{drop.code}", drop.reason, streak=not registered)
            return "registered" if registered else "failed"
        if drop.code == "sasl-refused":
            with self._lock:
                self._sasl = "refused"
        if drop.code != "stopped":
            self._set_state(drop.code)
            self._record(f"mesh-{drop.code}", drop.reason)
        return drop.code

    async def _readline(self, reader: asyncio.StreamReader, wait_s: float) -> Optional[str]:
        """One line, or ``None`` after *wait_s*; EOF raises ``_Dropped``; stop raises it too."""
        stop = self._stop
        assert stop is not None  # nosec B101 - set by start()
        read = asyncio.ensure_future(reader.readline())
        halt = asyncio.ensure_future(stop.wait())
        try:
            done, _ = await asyncio.wait(
                {read, halt}, timeout=max(0.0, wait_s), return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            halt.cancel()
        if read in done:
            raw = read.result()
            if not raw:
                raise _Dropped("connection-dropped", "eof")
            return raw.decode("utf-8", errors="replace")
        read.cancel()
        try:
            await read
        except _QUIET_ENDINGS:
            pass
        if halt in done:
            raise _Dropped("stopped")
        return None

    async def _register(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        end = time.monotonic() + self._config.register_deadline
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise _Dropped("register-timeout", "no 001 within register_deadline")
            raw = await self._readline(reader, remaining)
            if raw is None:
                continue
            msg = parse_line(raw)
            if msg is not None and self._register_line(msg, writer):
                return

    def _register_line(self, msg: IrcLine, writer: asyncio.StreamWriter) -> bool:
        """One line before 001; ``True`` on 001. Refusals raise ``_Dropped``."""
        command = msg.command
        if command == "001":
            self._on_welcome(msg)
            return True
        if command == "433":
            raise _Dropped("nick-taken", "433 ERR_NICKNAMEINUSE")
        if command == "432":
            raise _Dropped("nick-refused", "432 ERR_ERRONEUSNICKNAME")
        if self._sasl_phase and self._sasl_step(msg, writer):
            return False
        if command in _SASL_PERMANENT and not self._config.sasl_secret:
            # The nick now has an account and this daemon holds no secret: retrying
            # would only feed the server's failure limiter.
            raise _Dropped("sasl-refused", f"{command}: the nick needs an account")
        self._handle_common(msg, writer)
        return False

    async def _teardown(self, writer: asyncio.StreamWriter, *, quit_first: bool) -> None:
        self._writer = None
        with self._lock:
            self._joined.clear()
            self._who_done.clear()
            self._who_pending.clear()
            self._message_tags = False
            budget = self._close_budget
        try:
            if quit_first:
                with self._lock:
                    self._presence = ("draining", _utc_now())
                if not self._presence_unsupported:
                    writer.write((self._presence_line() + "\r\n").encode("utf-8"))
                    self._count("presence_sent")
                writer.write(b"QUIT :Gwen is leaving\r\n")
                await asyncio.wait_for(writer.drain(), timeout=max(0.01, budget / 2))
        except OSError:  # TimeoutError and ConnectionError are OSErrors
            pass
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=max(0.01, budget / 2))
        except OSError:  # TimeoutError and ConnectionError are OSErrors
            pass
        except Exception:  # noqa: BLE001  # a raising close is reported, not raised
            with self._lock:
                self._close_error = True
