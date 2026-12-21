"""embodiment.http.server — the daemon's HTTP surface: static, stream, control.

Task ``t16`` of the ``realtime-embodiment-app`` plan. One stdlib
``ThreadingHTTPServer``, four things served, and a guard
(:mod:`embodiment.http.guard`) in front of the two that matter:

======================  ========  ==================================
route                   guarded   what it is
======================  ========  ==================================
``GET /``               no        ``web/dist/index.html``
``GET /assets/…``       no        the dashboard's own files
``GET /api/events``     **yes**   the SSE projection of the event bus
``GET /api/status``     **yes**   the daemon's status snapshot
``POST /api/voice/start``  **yes**   start listening
``POST /api/voice/stop``   **yes**   stop listening
``POST /api/mic/mute``     **yes**   ``{"muted": true|false}``
``POST /api/chat``         **yes**   ``{"message", "conversation"?}``: a typed turn; with a
                                      conversation id it continues that conversation
``POST /api/inlet/event``  **inlet** ``{"id", "source", "type", "text", ...}``: one relayed
                                      event, on the inlet's own credential (t14)
``GET /api/library``       **yes**   the catalog: ``{"items": [...]}`` (503 down)
``GET /api/library/{id}``  **yes**   ``{"item": {...}, "passages": [...]}`` (503 down)
``GET /api/library/search?q=``  **yes**  ``{"hits": [...]}`` (503 down)
``GET /api/todos``         **yes**   ``{"groups": [...]}``
``POST /api/todos/{id}``   **yes**   ``{"done": true|false}``: mark one to-do (d16)
``GET /api/runs``          **yes**   ``{"runs": [...]}``: the runs lane's runs (D5 t16)
``GET /api/runs/{id}``     **yes**   one run with its pending questions
``GET /api/runs/{id}/events``  **yes**  a run's History, projected (D5 t22)
``POST /api/runs/{id}/steer|stop|answer``  **yes**  steer, stop or answer a run
``GET /api/arrivals?after=&since=&unseen=``  **yes**  arrivals after an id or a time
``POST /api/arrivals/seen``  **yes**  ``{"ids": [...]}``: mark arrivals seen
``GET|POST /api/arrivals/default``  **yes**  the default conversation for events: read, move, new
``GET /api/context/points``  **yes**  the context's points for the strip: vectors, no text (D5 t20)
``GET /api/reading``       **yes**   ``{"positions": [...]}``: Gwen's saved reading positions
``GET /api/reading/{id}/next?section=&paragraph=``  **yes**  one unit, or ``{"done": true}``
``POST /api/reading/{id}/heard``  **yes**  ``{"position"}`` -> ``{"moved", "cursor"}``
``POST /api/reading/{id}/clear``  **yes**  drop the item's saved position
``GET /api/conversations``      **yes**  past conversations: ``{"conversations": [...]}``
``GET /api/conversations/{id}`` **yes**  ``{"conversation": {...}, "turns": [...]}``
======================  ========  ==================================

The inlet (``POST /api/inlet/event``) is guarded by its own credential, not the install
secret: the contents of the ``inlet-credential`` file in the state directory, sent as
``Authorization: Bearer <credential>`` and in no other header, and never on the public
hostname. It answers ``{"ok", "code", "id", "outcome"}``. In this release nothing sets the
credential or binds the control, so it answers 401 (503 if it were set and still unbound).
``POST /api/chat`` adds ``"silent": true`` to its answer, and only then, when the turn
chose silence (``stay_silent``); the reply is then empty.

Static assets are unguarded because the dashboard must load before it can
present a credential; they carry no secret, which
``tests/test_http_server.py`` proves by planting a marker. **The stream is
guarded**: it carries the transcript, so it is as sensitive as any write.

Loopback bind unless the operator says otherwise
------------------------------------------------
:func:`resolve_bind` refuses a routable bind address without ``--bind-public``
and raises :class:`~embodiment.cli._errors.CliError` with a hint, which is the
repo's error contract. It is deliberately conservative: ``localhost`` and any
address ``ipaddress`` calls loopback pass, and **everything else fails**,
including a hostname that might well resolve to 127.0.0.1. A name this module
would have to resolve to classify is a name whose answer can change between
the check and the bind, so it is refused rather than looked up.

The gateway key is never here
------------------------------
Nothing in this module reads a model-gateway key: the daemon talks to lobes,
the browser talks to the daemon, and the two conversations do not share a
credential. The key appears in :attr:`ServerConfig.redact` for one purpose —
an event whose serialised form contains a configured secret is **dropped from
the stream** and recorded as :data:`SECRET_IN_STREAM_CODE`, so a leak
introduced upstream is stopped here and is visible rather than streamed to
every attached dashboard. That is defence in depth behind
:class:`embodiment.bus.Bus`'s own ``redact=``, not a substitute for it.

Degrade, never raise; and never go quiet
-----------------------------------------
No request produces a traceback and none produces a 500 for a *foreseeable*
environment state. A missing ``web/dist`` serves a one-line text page and
records :data:`NO_DASHBOARD_CODE`. An unbound control callable answers 503 and
records :data:`CONTROL_UNBOUND_CODE` — t15 binds them; until then the surface
exists and says so. A control callable that raises is a 500, a recorded
:data:`CONTROL_FAILED_CODE` **described through**
:func:`embodiment.safe_reason.describe_exception`, and a still-serving daemon.
Every one of those is counted in :meth:`DashboardServer.status`, and the
records themselves are bounded (:data:`MAX_DEGRADATION_CODES` distinct codes,
first occurrence kept, the rest counted) so a hostile client cannot turn the
ledger into a memory leak.

Shutdown is a feature
----------------------
:meth:`DashboardServer.shutdown` is idempotent, never raises, returns inside
its deadline and reports what it left: it sets the stop flag first, closes
every live stream subscription (which wakes each SSE thread out of its bounded
``get``), stops the accept loop under a bounded join, and closes the listening
socket. Handler threads are daemon threads, so a wedged client can never keep
the process alive.

What is bounded, and why each bound exists
-------------------------------------------
Concurrent SSE streams (:data:`DEFAULT_MAX_STREAMS`) — each one owns a thread
and a bus subscription, so this is the real resource. A stream's slot is freed
when its next **write** fails, which is the one measurement a reader should
not have to make themselves: a client that vanished without closing (a laptop
lid, a dropped link) keeps its slot until the next event or the next keepalive
tries to reach it, so the worst-case hold is :attr:`ServerConfig.keepalive_s`
plus the socket timeout, not forever. A client that is connected and has
stopped reading is dropped on the socket timeout and recorded as
:data:`STREAM_WRITE_TIMEOUT_CODE`; an ordinary disconnect is counted only.
Request body bytes (:data:`DEFAULT_MAX_BODY_BYTES`) — read only after
``Content-Length`` has been checked, never after. The socket's own timeout — a client that opens a
connection and says nothing must not hold a thread. Every number here is a
**judgement call**, not a measurement; they are named constants so the task
that measures them has one place to change.
"""

from __future__ import annotations

from pathlib import Path

from embodiment.http.server_app import DashboardServer
from embodiment.http.server_codes import (
    ACCESS_STREAM_MAX_S,
    BAD_REQUEST_CODE,
    BODY_TOO_LARGE_CODE,
    CONTEXT_POINTS_ROUTE,
    CONTROL_BUSY_CODE,
    CONTROL_FAILED_CODE,
    CONTROL_TIMEOUT_CODE,
    CONTROL_UNBOUND_CODE,
    CONVERSATION_BUSY_CODE,
    CONVERSATION_NOT_FOUND_CODE,
    CONVERSATIONS_ROUTE,
    INLET_BAD_EVENT_CODE,
    INLET_BODY_MAX_BYTES,
    INLET_NAME_MAX_CHARS,
    INLET_ROUTE,
    INLET_TEXT_MAX_CHARS,
    INLET_TIME_MAX_CHARS,
    LENGTH_REQUIRED_CODE,
    LIBRARY_BAD_REQUEST_CODE,
    LIBRARY_BAD_SHAPE_CODE,
    LIBRARY_NOT_CONFIGURED_CODE,
    LIBRARY_NOT_FOUND_CODE,
    LIBRARY_QUERY_MAX_CHARS,
    LIBRARY_ROUTE,
    LIBRARY_SEARCH_ROUTE,
    LIBRARY_UNAVAILABLE_CODE,
    MAX_DEGRADATION_CODES,
    MEMORY_UNAVAILABLE_CODE,
    NEW_CONVERSATION_ROUTE,
    NO_BUS_CODE,
    NO_DASHBOARD_CODE,
    NO_DASHBOARD_PAGE,
    SECRET_IN_STREAM_CODE,
    SPEAK_TRUNCATED_HEADER,
    STATIC_REFUSED_CODE,
    STATIC_UNREADABLE_CODE,
    STREAM_EXPIRED_REASON,
    STREAM_FAILED_CODE,
    STREAM_ROUTE,
    STREAM_WRITE_TIMEOUT_CODE,
    TEXT_REFUSED_CODE,
    TODOS_ROUTE,
    TODOS_UNAVAILABLE_CODE,
    TOO_MANY_STREAMS_CODE,
)
from embodiment.http.server_limits import (
    CHAT_COMPLETION_S,
    CHAT_MAX_COMPLETIONS,
    CHAT_RECALL_S,
    CLIP_READ_DEADLINE_S,
    CLIP_UPLINK_FLOOR_BYTES_PER_S,
    CONTROL_SLACK_S,
    DEFAULT_CHAT_TIMEOUT_S,
    DEFAULT_CLIP_TIMEOUT_S,
    DEFAULT_CONTROL_TIMEOUT_S,
    DEFAULT_CONTROL_WORKERS,
    DEFAULT_KEEPALIVE_S,
    DEFAULT_LIBRARY_ITEM_TIMEOUT_S,
    DEFAULT_LIBRARY_SEARCH_TIMEOUT_S,
    DEFAULT_LIBRARY_TIMEOUT_S,
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MAX_STREAMS,
    DEFAULT_PORT,
    DEFAULT_SOCKET_TIMEOUT_S,
    DEFAULT_SPEAK_TIMEOUT_S,
    DEFAULT_STREAM_POLL_S,
    DEFAULT_TEXT_WORKERS,
    DEFAULT_TODOS_TIMEOUT_S,
    LIBRARY_ANCHOR_BUDGET_S,
    LIBRARY_ITEM_BOUND_S,
    LIBRARY_READ_BOUND_S,
    LIBRARY_REQUEST_DEADLINE_S,
    LIBRARY_SEARCH_BOUND_S,
    MAX_CONTROL_INFLIGHT,
    MAX_TEXT_INFLIGHT,
    TEXT_BODY_MAX_BYTES,
    TODOS_READ_BOUND_S,
)
from embodiment.http.server_types import ControlOutcome, Controls, ServerCloseReport, ServerConfig
from embodiment.http.server_util import (
    _guard_status,
    is_loopback_address,
    redaction_forms,
    resolve_bind,
)

__all__ = [
    "DEFAULT_PORT",
    "DEFAULT_MAX_STREAMS",
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_STREAM_POLL_S",
    "DEFAULT_KEEPALIVE_S",
    "DEFAULT_SOCKET_TIMEOUT_S",
    "MAX_DEGRADATION_CODES",
    "NO_DASHBOARD_CODE",
    "CONTROL_UNBOUND_CODE",
    "CONTROL_FAILED_CODE",
    "CONTROL_TIMEOUT_CODE",
    "CONTROL_BUSY_CODE",
    "DEFAULT_CONTROL_TIMEOUT_S",
    "DEFAULT_CONTROL_WORKERS",
    "DEFAULT_TEXT_WORKERS",
    "CHAT_RECALL_S",
    "CHAT_COMPLETION_S",
    "CHAT_MAX_COMPLETIONS",
    "CONTROL_SLACK_S",
    "DEFAULT_CHAT_TIMEOUT_S",
    "DEFAULT_SPEAK_TIMEOUT_S",
    "DEFAULT_CLIP_TIMEOUT_S",
    "TEXT_BODY_MAX_BYTES",
    "CLIP_READ_DEADLINE_S",
    "CLIP_UPLINK_FLOOR_BYTES_PER_S",
    "ACCESS_STREAM_MAX_S",
    "LENGTH_REQUIRED_CODE",
    "TEXT_REFUSED_CODE",
    "STREAM_EXPIRED_REASON",
    "MAX_CONTROL_INFLIGHT",
    "MAX_TEXT_INFLIGHT",
    "LIBRARY_ROUTE",
    "CONVERSATIONS_ROUTE",
    "CONVERSATION_NOT_FOUND_CODE",
    "LIBRARY_SEARCH_ROUTE",
    "TODOS_ROUTE",
    "LIBRARY_NOT_CONFIGURED_CODE",
    "MEMORY_UNAVAILABLE_CODE",
    "TODOS_UNAVAILABLE_CODE",
    "BAD_REQUEST_CODE",
    "BODY_TOO_LARGE_CODE",
    "TOO_MANY_STREAMS_CODE",
    "SECRET_IN_STREAM_CODE",
    "STREAM_FAILED_CODE",
    "STREAM_WRITE_TIMEOUT_CODE",
    "STATIC_REFUSED_CODE",
    "STATIC_UNREADABLE_CODE",
    "NO_BUS_CODE",
    "STREAM_ROUTE",
    "NO_DASHBOARD_PAGE",
    "Controls",
    "ServerConfig",
    "ServerCloseReport",
    "DashboardServer",
    "resolve_bind",
    "default_dist_dir",
    "redaction_forms",
    "ControlOutcome",
    "is_loopback_address",
    "CONTEXT_POINTS_ROUTE",
    "CONVERSATION_BUSY_CODE",
    "DEFAULT_LIBRARY_ITEM_TIMEOUT_S",
    "DEFAULT_LIBRARY_SEARCH_TIMEOUT_S",
    "DEFAULT_LIBRARY_TIMEOUT_S",
    "DEFAULT_TODOS_TIMEOUT_S",
    "INLET_BAD_EVENT_CODE",
    "INLET_BODY_MAX_BYTES",
    "INLET_NAME_MAX_CHARS",
    "INLET_ROUTE",
    "INLET_TEXT_MAX_CHARS",
    "INLET_TIME_MAX_CHARS",
    "LIBRARY_ANCHOR_BUDGET_S",
    "LIBRARY_BAD_REQUEST_CODE",
    "LIBRARY_BAD_SHAPE_CODE",
    "LIBRARY_ITEM_BOUND_S",
    "LIBRARY_NOT_FOUND_CODE",
    "LIBRARY_QUERY_MAX_CHARS",
    "LIBRARY_READ_BOUND_S",
    "LIBRARY_REQUEST_DEADLINE_S",
    "LIBRARY_SEARCH_BOUND_S",
    "LIBRARY_UNAVAILABLE_CODE",
    "NEW_CONVERSATION_ROUTE",
    "SPEAK_TRUNCATED_HEADER",
    "TODOS_READ_BOUND_S",
    "_guard_status",  # private, but a test reads it through this module
]


def default_dist_dir() -> Path:
    """Where the built dashboard is, in whichever layout this package is in.

    The dashboard ships **inside** the package (task ``t19``, a hatch
    force-include), so the build sits at two different depths depending on how
    embodiment arrived:

    * an installed wheel — ``<site-packages>/embodiment/web/dist``, one level
      up from this module's own directory;
    * a dev checkout — ``<repo>/web/dist``, two levels up, beside the package
      rather than inside it.

    Both are probed, installed first, and a candidate counts only when its
    ``index.html`` exists: an empty ``web/dist`` left behind by a failed build
    is not a dashboard. When neither is built the **dev-tree** path is
    returned, so the recorded :data:`NO_DASHBOARD_CODE` state and
    ``status()['dist_dir']`` still name somewhere a human would look rather
    than a path that could never have existed.

    Found by installing the real wheel, not by a test: resolving only the dev
    depth meant every install reported no dashboard while the dashboard was
    sitting inside the package.
    """
    here = Path(__file__).resolve()
    installed = here.parents[1] / "web" / "dist"
    dev_tree = here.parents[2] / "web" / "dist"
    for candidate in (installed, dev_tree):
        if (candidate / "index.html").is_file():
            return candidate
    return dev_tree
