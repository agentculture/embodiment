"""embodiment.mesh_client.sasl — SASL PLAIN for :class:`embodiment.mesh_client.MeshClient`, as a
mixin (split out of it; ``MeshClient`` inherits it, so every method keeps its name and behaviour).

The wire, as agentirc answers it (read from ``agentirc/client.py`` and
``agentirc/protocol.py``, not guessed):

* **Account (SASL PLAIN; agentirc 9.14 ``docs/accounts.md``; embodiment#121 part 2).**
  With a secret configured (:data:`ENV_AGENT_SECRET`, taken out of the
  environment once by :func:`take_agent_secret`), the client opens with
  ``CAP LS 302``, sends NICK and USER, asks ``CAP REQ :sasl message-tags``,
  answers ``AUTHENTICATE +`` with ``base64("\\0<nick>\\0<secret>")`` in
  400-byte chunks, and sends ``CAP END`` on ``903``; the server holds ``001``
  until then. ``904``/``905``/``908``/``902`` are permanent: ``mesh-sasl-refused``,
  and the client stays off until the daemon restarts (culture's own agents exit
  78; Gwen's daemon keeps her voice and page, so only the mesh lane stops). ``906``
  (aborted) is retried with the usual backoff. A server that does not advertise
  ``sasl`` records ``mesh-sasl-unavailable`` once and is joined as before (no flag
  day). Without a secret the wire is byte-identical to the unauthenticated one.
  The secret is never in a record, a status, a ``repr`` or a log. One limit of
  delivery by environment, which is culture's contract: removing it keeps children
  from inheriting it, but the kernel's copy in ``/proc/<pid>/environ`` keeps the
  value it started with, readable by processes of the same user.
"""

from __future__ import annotations

import asyncio

from embodiment.mesh_client.values import _SASL_PERMANENT, IrcLine, sasl_plain_lines
from embodiment.mesh_client.wire import _Dropped


class _MeshSasl:
    """The negotiation, one line at a time."""

    # ── SASL PLAIN (embodiment#121 part 2) ─────────────────────────────────
    def _sasl_step(self, msg: IrcLine, writer: asyncio.StreamWriter) -> bool:
        """One negotiation line; ``True`` when it was SASL's. Raises ``_Dropped`` on a
        refusal: permanent numerics end the lane, ``906`` (aborted) is retried."""
        command = msg.command
        if command in _SASL_PERMANENT:
            self._sasl_phase = ""
            raise _Dropped("sasl-refused", f"{command} from the server")
        if command == "906":
            self._sasl_phase = ""
            raise _Dropped("sasl-aborted", "906 ERR_SASLABORTED")
        if command == "CAP" and len(msg.params) >= 3:
            return self._sasl_cap(msg, writer)
        if command == "AUTHENTICATE" and self._sasl_phase == "auth":
            if msg.params and msg.params[0] == "+":
                for line in sasl_plain_lines(self._config.nick, self._config.sasl_secret):
                    writer.write((line + "\r\n").encode("ascii"))
            return True
        if command == "903":
            self._sasl_phase = ""
            with self._lock:
                self._sasl = "authenticated"
            writer.write(b"CAP END\r\n")
            return True
        return command == "900"  # "you are now logged in as": nothing to do

    def _sasl_cap(self, msg: IrcLine, writer: asyncio.StreamWriter) -> bool:
        sub_command = msg.params[1].upper()
        if sub_command == "LS" and self._sasl_phase == "ls":
            self._sasl_caps.extend(msg.params[-1].split())
            if len(msg.params) >= 4 and msg.params[2] == "*":
                return True  # a multi-line LS: more follows
            offered = any(c == "sasl" or c.startswith("sasl=") for c in self._sasl_caps)
            if offered:
                self._sasl_phase = "req"
                writer.write(b"CAP REQ :sasl message-tags\r\n")
            else:
                self._sasl_without()
                writer.write(b"CAP REQ :message-tags\r\nCAP END\r\n")
            return True
        if sub_command == "ACK" and self._sasl_phase == "req":
            self._on_cap(msg)
            if "sasl" in msg.params[2].split():
                self._sasl_phase = "auth"
                writer.write(b"AUTHENTICATE PLAIN\r\n")
            return True
        if sub_command == "NAK" and self._sasl_phase == "req":
            self._sasl_without()
            writer.write(b"CAP REQ :message-tags\r\nCAP END\r\n")
            return True
        return False

    def _sasl_without(self) -> None:
        """The server offers no SASL: join unauthenticated, as before (no flag day)."""
        self._sasl_phase = ""
        with self._lock:
            self._sasl = "unavailable"
        self._record_once("mesh-sasl-unavailable", "the server does not offer sasl")
