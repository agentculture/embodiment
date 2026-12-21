"""embodiment.mesh_values — the constants, values and configuration of :mod:`embodiment.mesh_client`
(split out of it; ``embodiment.mesh_client`` re-exports every name here).

Clocks, each derived from what it bounds:

* ``connect_deadline`` bounds the TCP connect, ``register_deadline`` the wait
  for ``001``. The reconnect delay doubles from ``backoff_initial`` and is
  capped at ``backoff_max``, so :attr:`MeshConfig.reconnect_bound` —
  ``backoff_max + connect_deadline + register_deadline`` — is the worst-case
  time between the server returning and Gwen being registered again.
* ``ping_interval`` of inbound silence sends a PING; ``ping_timeout`` more
  without any line declares the connection dropped. agentirc pings an idle
  client after 60 s and reaps it at 180 s, so a client that never sent its own
  PING would learn of a silently dead server only from the kernel; the client
  side bound is :attr:`MeshConfig.liveness_bound`.
* ``presence_heartbeat`` re-sends a busy state's PRESENCE. agentirc's
  ``heartbeat_interval_seconds`` defaults to 30 and its stale threshold to 90 (a
  busy row older than that is flagged ``presumed_hung``), so 25 s keeps a row
  fresh with one beat of slack. ``idle`` never goes stale and is not re-sent.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import os
import re
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Optional

ENV_MESH = "EMBODIMENT_MESH"
ENV_NICK = "EMBODIMENT_MESH_NICK"
ENV_SERVER = "EMBODIMENT_MESH_SERVER"
ENV_CHANNELS = "EMBODIMENT_MESH_CHANNELS"
#: Gwen's mesh account secret, injected by ``grant run --inject`` in her unit
#: (culture#506). Read ONCE and removed from the environment: :func:`take_agent_secret`.
ENV_AGENT_SECRET = "CULTURE_AGENT_SECRET"  # nosec B105 - an env var NAME, not a secret

DEFAULT_NICK = "spark-gwen"
DEFAULT_SERVER = "localhost:6667"
DEFAULT_CHANNELS = ("#general",)

#: agentirc's ``MAX_INBOUND_LINE`` (``agentirc/_internal/constants.py``).
MAX_LINE_BYTES = 8192
#: agentirc's thread-name regex (``agentirc/skills/threads.py``).
THREAD_NAME_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,30}[a-zA-Z0-9])?$")
_NICK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-\[\]\\`^{}|]{0,63}$")
_CHANNEL_RE = re.compile(r"^#[^\s,\x00\x07]{1,63}$")
_THREAD_PREFIX_RE = re.compile(r"^\[thread:([a-zA-Z0-9-]{1,32})\] ?(.*)$", re.DOTALL)
_SYSTEM_PREFIX = "system-"
_OFF_VALUES = frozenset({"off", "0", "false", "no"})
_LEDGER_MAX = 64
_OUTBOX_MAX = 256
_THREAD_TAG = "agentirc.io/thread"
_TAG_UNESCAPES = {":": ";", "s": " ", "\\": "\\", "r": "\r", "n": "\n"}

#: How a cancelled read or writer task may end; anything else propagates and is recorded.
_QUIET_ENDINGS = (
    asyncio.CancelledError,
    asyncio.IncompleteReadError,
    ConnectionError,
    OSError,
    ValueError,
)

_TERMINAL = frozenset({"nick-taken", "nick-refused", "sasl-refused", "stopped"})
#: Numerics that end a SASL attempt for good (agentirc closes the connection after them).
_SASL_PERMANENT = frozenset({"902", "904", "905", "908"})
#: IRCv3 SASL's chunk size: a chunk of exactly this length means more follows.
SASL_CHUNK = 400


def take_agent_secret(env: Optional[Any] = None) -> str:
    """Remove :data:`ENV_AGENT_SECRET` from *env* (``os.environ``) and return it, stripped.

    Called once at the top of the daemon's ``main()``, before any child process is
    started, so no child ever inherits it (culture#506, embodiment#121)."""
    target = os.environ if env is None else env
    value = target.pop(ENV_AGENT_SECRET, "") or ""
    return value.strip()


def sasl_plain_lines(nick: str, secret: str) -> list[str]:
    """The ``AUTHENTICATE`` lines carrying PLAIN's ``\\0<nick>\\0<secret>``, 400-chunked."""
    payload = base64.b64encode(b"\0" + nick.encode() + b"\0" + secret.encode()).decode("ascii")
    chunks = [payload[i : i + SASL_CHUNK] for i in range(0, len(payload), SASL_CHUNK)]
    lines = [f"AUTHENTICATE {chunk}" for chunk in chunks]
    if len(payload) % SASL_CHUNK == 0:
        lines.append("AUTHENTICATE +")  # a payload that is a multiple of 400 ends with "+"
    return lines


#: The six states of culture's PRESENCE contract (``protocol/extensions/presence.md``).
PRESENCE_STATES = ("idle", "listening", "thinking", "working", "draining", "offline")
#: The states agentirc flags ``presumed_hung`` when their heartbeat stops.
PRESENCE_BUSY = frozenset({"listening", "thinking", "working", "draining"})


def _unsent_messages(outbox: "asyncio.Queue[str]") -> int:
    """Empty *outbox*; the message lines in it (PRIVMSG/THREAD). A queued PRESENCE line
    is not a lost message, so it is not a dropped send."""
    left = 0
    while not outbox.empty():
        if outbox.get_nowait().startswith(("PRIVMSG", "THREAD")):
            left += 1
    return left


def _utc_now() -> str:
    """ISO-8601 UTC at second precision with ``Z``, the form agentirc stamps itself."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    return now.isoformat().replace("+00:00", "Z")


# ── values ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MeshDegradation:
    """One host-visible mesh degradation; the same ``code``/``reason`` shape as the rest."""

    code: str
    reason: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class MeshCloseReport:
    """What :meth:`MeshClient.close` finished. ``graceful`` is derived, never stored."""

    deadline_exceeded: bool = False
    close_error: bool = False
    dropped_sends: int = 0

    @property
    def graceful(self) -> bool:
        return not self.deadline_exceeded and not self.close_error

    def to_dict(self) -> dict[str, Any]:
        return {
            "graceful": self.graceful,
            "deadline_exceeded": self.deadline_exceeded,
            "close_error": self.close_error,
            "dropped_sends": self.dropped_sends,
        }


@dataclass(frozen=True)
class MeshMessage:
    """One inbound PRIVMSG delivered to the callback.

    ``channel`` is ``None`` for a direct message. ``mention`` is true for a
    direct message or when the text names Gwen's nick as a whole word.
    ``addressed`` is narrower: a direct message, or a line that *starts* with her nick
    (``spark-gwen: ...``, ``spark-gwen, ...``, ``@spark-gwen ...``). A notice that only
    names her ("spark-gwen just joined #general") is a mention, not an address (t19 live,
    2026-10-31: Gwen answered three join notices on #general).
    ``msgid``/``server_time``/``thread`` come from the IRCv3 tags and are empty
    when the server sent none.
    """

    sender: str
    target: str
    text: str
    channel: Optional[str]
    direct: bool
    mention: bool
    addressed: bool = False
    msgid: str = ""
    server_time: str = ""
    thread: str = ""


@dataclass(frozen=True)
class IrcLine:
    tags: dict[str, str]
    prefix: str
    command: str
    params: list[str]

    @property
    def nick(self) -> str:
        return self.prefix.split("!", 1)[0].split("@", 1)[0]


@dataclass(frozen=True)
class MeshConfig:
    """What the mesh client runs under. The nick is configuration, never inferred."""

    enabled: bool = True
    nick: str = DEFAULT_NICK
    host: str = "localhost"
    port: int = 6667
    channels: tuple[str, ...] = DEFAULT_CHANNELS
    connect_deadline: float = 5.0
    register_deadline: float = 10.0
    backoff_initial: float = 1.0
    backoff_max: float = 30.0
    ping_interval: float = 60.0
    ping_timeout: float = 30.0
    #: Under agentirc's 30 s ``heartbeat_interval_seconds`` (stale at 90 s).
    presence_heartbeat: float = 25.0
    close_deadline: float = 3.0
    #: A configuration problem found by :meth:`from_env`; the client records it
    #: and stays off rather than raising.
    error: str = ""
    #: The mesh account secret (SASL PLAIN). Never read by :meth:`from_env` (pass it
    #: from :func:`take_agent_secret`), never in ``repr``, never compared.
    sasl_secret: str = field(default="", repr=False, compare=False)

    @property
    def reconnect_bound(self) -> float:
        """Worst-case seconds from the server returning to Gwen registered again."""
        return (
            float(self.backoff_max) + float(self.connect_deadline) + float(self.register_deadline)
        )

    @property
    def liveness_bound(self) -> float:
        """Worst-case seconds between the server going silent and the client knowing."""
        return float(self.ping_interval) + float(self.ping_timeout)

    def backoff(self, attempt: int) -> float:
        """Delay before reconnect *attempt* (0-based): doubling, capped at ``backoff_max``."""
        step = float(self.backoff_initial) * (2 ** min(max(attempt, 0), 32))
        return min(float(self.backoff_max), step)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None, **overrides: Any) -> "MeshConfig":
        """Resolve from the shared env names; never raises (a bad value sets ``error``)."""
        if env is None:
            env = os.environ
        enabled = (env.get(ENV_MESH) or "on").strip().lower() not in _OFF_VALUES
        nick = (env.get(ENV_NICK) or DEFAULT_NICK).strip()
        host, port, error = "localhost", 6667, ""
        parsed = _parse_server(env.get(ENV_SERVER) or DEFAULT_SERVER)
        if parsed is None:
            error = "mesh-config-invalid"
        else:
            host, port = parsed
        raw_channels = env.get(ENV_CHANNELS)
        channels = DEFAULT_CHANNELS if raw_channels is None else _parse_channels(raw_channels)
        base = cls(enabled=enabled, nick=nick, host=host, port=port, channels=channels, error=error)
        return replace(base, **overrides) if overrides else base


def _parse_server(value: str) -> Optional[tuple[str, int]]:
    host, sep, port_text = value.strip().rpartition(":")
    if not sep or not host or not port_text.isdigit():
        return None
    port = int(port_text)
    if not 0 < port < 65536:
        return None
    return host, port


def _parse_channels(value: str) -> tuple[str, ...]:
    seen: list[str] = []
    for part in value.split(","):
        name = part.strip()
        if _CHANNEL_RE.match(name) and name not in seen:
            seen.append(name)
    return tuple(seen)
