"""embodiment.mesh_client — Gwen's own mesh client: stdlib IRC to agentirc.

One connection per daemon, ``asyncio`` streams only, no ``culture`` CLI
subprocess. The daemon runs the client on its own loop thread
(:meth:`MeshClient.start`) and is the only sender as the configured nick
(``spark-gwen`` by default); :meth:`send`, :meth:`create_thread` and
:meth:`reply_thread` are safe to call from any thread.

Degrade, never raise: a refused connect, a drop, a timeout, a failing
callback — each is a :class:`MeshDegradation` on a bounded ledger and a
running daemon. Reasons are fixed vocabulary or
:func:`embodiment.safe_reason.describe_exception`; they never carry message
text, a nick a remote party chose, or a secret.

This module is the facade and holds :class:`MeshClient`'s class statement; the rest
of the original module now lives beside it, with its part of this design record
moved to the module whose code it describes. Every name is still importable here:

- :mod:`embodiment.mesh_client.values` — constants, values, :class:`MeshConfig` ("Clocks").
- :mod:`embodiment.mesh_client.wire` — line parsing and framing ("Line length").
- :mod:`embodiment.mesh_client.state`, :mod:`embodiment.mesh_client.api` — the
  constructor, lifecycle, presence setter and send side ("Threads", "No reply tags").
- :mod:`embodiment.mesh_client.session` — connect and registration ("Nick", "Capabilities").
- :mod:`embodiment.mesh_client.sasl` — SASL PLAIN ("Account").
- :mod:`embodiment.mesh_client.receive` — the registered run and delivery ("Servers visible").
- :mod:`embodiment.mesh_client.presence` — :class:`PresenceGauge` ("Presence").
"""

from __future__ import annotations

from embodiment.mesh_client.api import _MeshApi
from embodiment.mesh_client.presence import (  # noqa: F401  # re-exported
    PresenceGauge,
)
from embodiment.mesh_client.receive import _MeshReceive
from embodiment.mesh_client.sasl import _MeshSasl
from embodiment.mesh_client.session import _MeshSession
from embodiment.mesh_client.state import _MeshState
from embodiment.mesh_client.values import (  # noqa: F401  # re-exported
    _CHANNEL_RE,
    _LEDGER_MAX,
    _NICK_RE,
    _OFF_VALUES,
    _OUTBOX_MAX,
    _QUIET_ENDINGS,
    _SASL_PERMANENT,
    _SYSTEM_PREFIX,
    _TAG_UNESCAPES,
    _TERMINAL,
    _THREAD_PREFIX_RE,
    _THREAD_TAG,
    DEFAULT_CHANNELS,
    DEFAULT_NICK,
    DEFAULT_SERVER,
    ENV_AGENT_SECRET,
    ENV_CHANNELS,
    ENV_MESH,
    ENV_NICK,
    ENV_SERVER,
    MAX_LINE_BYTES,
    PRESENCE_BUSY,
    PRESENCE_STATES,
    SASL_CHUNK,
    THREAD_NAME_RE,
    IrcLine,
    MeshCloseReport,
    MeshConfig,
    MeshDegradation,
    MeshMessage,
    _parse_channels,
    _parse_server,
    _unsent_messages,
    _utc_now,
    sasl_plain_lines,
    take_agent_secret,
)
from embodiment.mesh_client.wire import (  # noqa: F401  # re-exported
    _chunks,
    _clean_lines,
    _Dropped,
    _framed,
    _raise_if_pump_ended,
    _unescape_tag,
    parse_line,
)

__all__ = [
    "DEFAULT_CHANNELS",
    "DEFAULT_NICK",
    "DEFAULT_SERVER",
    "ENV_AGENT_SECRET",
    "ENV_CHANNELS",
    "ENV_MESH",
    "ENV_NICK",
    "ENV_SERVER",
    "MAX_LINE_BYTES",
    "PRESENCE_BUSY",
    "PRESENCE_STATES",
    "THREAD_NAME_RE",
    "IrcLine",
    "MeshClient",
    "MeshCloseReport",
    "MeshConfig",
    "MeshDegradation",
    "MeshMessage",
    "PresenceGauge",
    "parse_line",
    "take_agent_secret",
]


class MeshClient(_MeshState, _MeshApi, _MeshSession, _MeshSasl, _MeshReceive):
    """Gwen's one connection to agentirc. Thread-safe API; runs on its own loop thread.

    *on_message* is called on the mesh loop thread, once per delivered PRIVMSG;
    it must hand off and return quickly (a slow callback stalls reading and
    PING answers). A raising callback is recorded as ``mesh-callback-failed``.
    """
