"""embodiment.mesh_client.api — the presence setter and the send side of
:class:`embodiment.mesh_client.MeshClient`, as a mixin (split out of it;
``MeshClient`` inherits it, so every method keeps its name and behaviour).

The wire, as agentirc answers it (read from ``agentirc/client.py`` and
``agentirc/protocol.py``, not guessed):

* **Threads.** ``THREAD CREATE #chan <name> :text`` and ``THREAD REPLY #chan
  <name> :text`` (``agentirc/skills/threads.py``); names match
  :data:`THREAD_NAME_RE`. Delivered thread messages carry the tag and, for
  compatibility, a ``[thread:<name>] `` text prefix, which is stripped here.
* **No reply tags.** agentirc builds every relayed PRIVMSG with its own
  ``msgid``/``time`` tags and drops client-sent tags, and has no
  ``echo-message`` — so ``+draft/reply`` does not exist on this wire and a
  sender never learns its own message's ``msgid``. Matching an answer to an ask
  goes through a thread name, which the sender chooses.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from embodiment.mesh_client.values import (
    _NICK_RE,
    _OUTBOX_MAX,
    PRESENCE_BUSY,
    PRESENCE_STATES,
    THREAD_NAME_RE,
    _utc_now,
)
from embodiment.mesh_client.wire import _framed


class _MeshApi:
    """``set_presence``, ``presence``, the beat, ``send``, ``create_thread``, ``reply_thread``."""

    # ── presence (any thread) ──────────────────────────────────────────────
    def set_presence(self, state: str) -> bool:
        """Publish *state* (one of :data:`PRESENCE_STATES`). ``False``: unknown state.

        The same state twice is no change and sends nothing (edge-triggered); a
        new one is sent now if registered, else after the next ``001``."""
        if state not in PRESENCE_STATES:
            return False
        with self._lock:
            if self._presence[0] == state:
                return True
            self._presence = (state, _utc_now())
            loop, wake = self._loop, self._presence_wake
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:  # loop closed: the next session publishes it
                pass
        return True

    @property
    def sasl_state(self) -> str:
        """``off`` (no secret), ``pending``, ``authenticated``, ``unavailable``, ``refused``."""
        with self._lock:
            return self._sasl

    def presence(self) -> dict[str, Any]:
        """What was last set to publish: ``state``, ``since``, and lines ``sent``."""
        with self._lock:
            state, since = self._presence
            return {"state": state, "since": since, "sent": self._counts["presence_sent"]}

    def _presence_line(self) -> str:
        with self._lock:
            state, since = self._presence
        payload = json.dumps({"state": state, "since": since}, separators=(",", ":"))
        return f"PRESENCE :{payload}"

    async def _beat(self, outbox: "asyncio.Queue[str]", wake: asyncio.Event) -> None:
        """Send PRESENCE on each change, and every ``presence_heartbeat`` while busy."""
        while True:
            with self._lock:
                busy = self._presence[0] in PRESENCE_BUSY
            timeout = float(self._config.presence_heartbeat) if busy else None
            try:
                await asyncio.wait_for(wake.wait(), timeout=timeout)
            except TimeoutError:
                pass
            wake.clear()
            if not self._presence_unsupported:
                outbox.put_nowait(self._presence_line())

    # ── send (any thread) ──────────────────────────────────────────────────
    def send(self, target: str, text: str) -> bool:
        """PRIVMSG an allow-listed channel or a nick. ``True`` means accepted for sending."""
        if not self._target_ok(target):
            return False
        return self._submit(_framed(f"PRIVMSG {target}", text))

    def create_thread(self, channel: str, name: str, text: str) -> bool:
        """``THREAD CREATE``; further lines of *text* follow as ``THREAD REPLY``."""
        if not self._thread_ok(channel, name):
            return False
        # Sized for the LONGER head (CREATE is one byte over REPLY), so the first line
        # fits too; the rest are re-headed as REPLY, which only makes them shorter.
        create = f"THREAD CREATE {channel} {name}"
        lines = _framed(create, text)
        if not lines:
            return False
        head = f"{create} :"
        rest = [f"THREAD REPLY {channel} {name} :" + line[len(head) :] for line in lines[1:]]
        return self._submit([lines[0], *rest])

    def reply_thread(self, channel: str, name: str, text: str) -> bool:
        """``THREAD REPLY`` into an existing thread."""
        if not self._thread_ok(channel, name):
            return False
        return self._submit(_framed(f"THREAD REPLY {channel} {name}", text))

    def _target_ok(self, target: str) -> bool:
        if not isinstance(target, str):
            return False
        if target.startswith("#"):
            return target.casefold() in self._allowed
        return bool(_NICK_RE.match(target))

    def _thread_ok(self, channel: str, name: str) -> bool:
        return (
            isinstance(channel, str)
            and isinstance(name, str)
            and channel.startswith("#")
            and channel.casefold() in self._allowed
            and bool(THREAD_NAME_RE.match(name))
        )

    def _submit(self, lines: list[str]) -> bool:
        if not lines:
            return False
        with self._lock:
            if self._state != "registered":
                return False
            loop = self._loop
        if loop is None:
            return False
        try:
            loop.call_soon_threadsafe(self._enqueue, lines)
        except RuntimeError:  # loop closed between the check and the call
            return False
        return True

    def _enqueue(self, lines: list[str]) -> None:
        outbox = self._outbox
        if outbox is None or self.state != "registered":
            self._count("dropped_sends", len(lines))
            return
        if outbox.qsize() + len(lines) > _OUTBOX_MAX:
            self._count("dropped_sends", len(lines))
            self._record("mesh-send-dropped", "outbox full", streak=True)
            return
        for line in lines:
            outbox.put_nowait(line)
