"""embodiment.mesh_client.wire — parsing and framing of IRC lines for :mod:`embodiment.mesh_client`
(split out of it; ``embodiment.mesh_client`` re-exports every name here).

The wire, as agentirc answers it (read from ``agentirc/client.py`` and
``agentirc/protocol.py``, not guessed):

* **Line length.** agentirc rejects an inbound line over 8192 bytes
  (``MAX_INBOUND_LINE``), so :data:`MAX_LINE_BYTES` is that number and every
  outbound line is chunked under it, CRLF included. Text never reaches the wire
  with a CR, LF or NUL in it: each line becomes its own message.
"""

from __future__ import annotations

import asyncio
import re
from typing import Optional

from embodiment.mesh_client.values import _TAG_UNESCAPES, MAX_LINE_BYTES, IrcLine
from embodiment.safe_reason import describe_exception

# ── wire ────────────────────────────────────────────────────────────────────


def _unescape_tag(value: str) -> str:
    out: list[str] = []
    chars = iter(value)
    for char in chars:
        if char == "\\":
            nxt = next(chars, "")
            out.append(_TAG_UNESCAPES.get(nxt, nxt))
        else:
            out.append(char)
    return "".join(out)


def parse_line(raw: str) -> Optional[IrcLine]:
    """One IRC line (tags, prefix, command, params); ``None`` when there is no command."""
    try:
        line = raw.rstrip("\r\n")
        tags: dict[str, str] = {}
        if line.startswith("@"):
            tag_text, _, line = line[1:].partition(" ")
            for item in tag_text.split(";"):
                if item:
                    key, _, value = item.partition("=")
                    tags[key] = _unescape_tag(value)
        line = line.lstrip(" ")
        prefix = ""
        if line.startswith(":"):
            prefix, _, line = line[1:].partition(" ")
        line = line.lstrip(" ")
        trailing: Optional[str] = None
        if " :" in line:
            line, _, trailing = line.partition(" :")
        elif line.startswith(":"):
            line, trailing = "", line[1:]
        parts = line.split()
        if not parts:
            return None
        params = parts[1:]
        if trailing is not None:
            params.append(trailing)
        return IrcLine(tags=tags, prefix=prefix, command=parts[0].upper(), params=params)
    except (AttributeError, IndexError, TypeError, ValueError):  # a non-str or a bad shape
        return None


def _clean_lines(text: str) -> list[str]:
    lines = []
    for line in re.split(r"\r\n|\r|\n", text.replace("\x00", "")):
        if line.strip():
            lines.append(line)
    return lines


def _chunks(text: str, budget: int) -> list[str]:
    """Split *text* into pieces of at most *budget* UTF-8 bytes, on character boundaries."""
    out: list[str] = []
    current: list[str] = []
    used = 0
    for char in text:
        size = len(char.encode("utf-8"))
        if used + size > budget and current:
            out.append("".join(current))
            current, used = [], 0
        current.append(char)
        used += size
    if current:
        out.append("".join(current))
    return out


def _framed(head: str, text: str) -> list[str]:
    """``head :chunk`` lines whose bytes, CRLF included, fit :data:`MAX_LINE_BYTES`."""
    budget = MAX_LINE_BYTES - len(f"{head} :".encode("utf-8")) - 2
    return [f"{head} :{chunk}" for line in _clean_lines(text) for chunk in _chunks(line, budget)]


# ── the client ──────────────────────────────────────────────────────────────


class _Dropped(Exception):
    """The connection ended; ``code`` says how."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


def _raise_if_pump_ended(pump: "asyncio.Future[None]") -> None:
    """The writer pump ended (raised or returned): the connection is dropped."""
    if not pump.done():
        return
    exc = pump.exception() if not pump.cancelled() else None
    raise _Dropped("connection-dropped", describe_exception(exc) if exc else "writer ended")
