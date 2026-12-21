"""The dashboard server's value types and its socket server."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from embodiment.daemon.text_turns import MAX_CLIP_BYTES
from embodiment.http.server.codes import ACCESS_STREAM_MAX_S, INLET_BODY_MAX_BYTES
from embodiment.http.server.limits import (
    CLIP_READ_DEADLINE_S,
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
    DEFAULT_RUNS_TIMEOUT_S,
    DEFAULT_SOCKET_TIMEOUT_S,
    DEFAULT_SPEAK_TIMEOUT_S,
    DEFAULT_STREAM_POLL_S,
    DEFAULT_TEXT_WORKERS,
    DEFAULT_TODOS_TIMEOUT_S,
    TEXT_BODY_MAX_BYTES,
)

if TYPE_CHECKING:
    from embodiment.http.server.app import DashboardServer


@dataclass(frozen=True)
class ControlOutcome:
    """What one bounded control call produced. ``ok`` decides which half is set."""

    ok: bool
    result: dict[str, Any]
    status: int
    code: str
    message: str


@dataclass(frozen=True)
class Controls:
    """The daemon's verbs, injected. ``None`` means "t15 has not bound it".

    Each callable returns a JSON-serialisable dict, which is echoed back under
    ``result``. **None of them may block**, and that is now enforced rather
    than merely documented (round 3 review): a call runs on a bounded pool and
    the request waits at most :attr:`ServerConfig.control_timeout_s` before
    answering 503 :data:`CONTROL_TIMEOUT_CODE`. A callable that overruns is
    *abandoned*, never killed — Python cannot kill a thread — so overrunning
    repeatedly exhausts :data:`MAX_CONTROL_INFLIGHT` and the refusal changes to
    :data:`CONTROL_BUSY_CODE`. Both are recorded; neither stops the daemon
    serving the dashboard, the stream, or anything else.
    """

    start_voice: Optional[Callable[[], dict[str, Any]]] = None
    #: ``new_conversation() -> {"started", "ended"}``: end the live conversation.
    new_conversation: Optional[Callable[[], dict[str, Any]]] = None
    stop_voice: Optional[Callable[[], dict[str, Any]]] = None
    set_mute: Optional[Callable[[bool], dict[str, Any]]] = None
    status: Optional[Callable[[], dict[str, Any]]] = None
    #: ``chat(message) -> {"ok", "reply", "sources", "turn_serial", "code", "http_status"}``.
    #: ``message`` is the JSON value of ``"message"`` as received (any type; the text layer
    #: refuses a non-string). Runs under :attr:`ServerConfig.chat_timeout_s`. A second
    #: argument, only when the body names one, is the conversation id it continues.
    chat: Optional[Callable[..., dict[str, Any]]] = None
    #: ``event_inlet(event) -> {"ok": True, "outcome": "accepted" | "duplicate" | ...}``,
    #: or ``{"ok": False, "code", "http_status"}`` to refuse. ``event`` is the validated
    #: body (see :func:`_inlet_event`). A repeated ``event["id"]`` answers ``ok`` and
    #: stores nothing: the store behind the control owns that, this route only passes
    #: the event on and returns what the control says. Runs under
    #: :attr:`ServerConfig.control_timeout_s` on the control pool. Unbound: 503.
    event_inlet: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None
    #: The run routes and the arrivals read (D5 t16; :mod:`embodiment.http.run_routes`).
    #: ``runs_list() -> {"ok", "runs"}``; ``run_show(run_id)``; ``run_steer(run_id,
    #: message, key)``; ``run_stop(run_id)``; ``run_answer(run_id, question_id, body, key)``;
    #: ``arrivals_after(after, since, unseen_only)``; ``arrivals_seen(ids)``. Each answers
    #: ``{"ok": True, ...}`` or ``{"ok": False, "code", "http_status"}`` and never holds a
    #: token. Unbound (no runs lane): 503 ``runs-not-configured``.
    #: The push routes (D5 t24; :mod:`embodiment.http.push_routes`): ``push_key()``,
    #: ``push_subscribe(subscription)``, ``push_unsubscribe(endpoint)``; each answers
    #: ``{"ok": True, ...}`` or ``{"ok": False, "code", "http_status"}`` and never an
    #: endpoint. Unbound (no public hostname): 503 ``push-not-configured``.
    push_key: Optional[Callable[[], dict[str, Any]]] = None
    push_subscribe: Optional[Callable[[Any], dict[str, Any]]] = None
    push_unsubscribe: Optional[Callable[[Any], dict[str, Any]]] = None
    runs_list: Optional[Callable[[], dict[str, Any]]] = None
    run_show: Optional[Callable[[str], dict[str, Any]]] = None
    #: ``run_events(run_id)``: a run's History, projected (``GET /api/runs/{id}/events``).
    run_events: Optional[Callable[[str], dict[str, Any]]] = None
    run_steer: Optional[Callable[..., dict[str, Any]]] = None
    run_stop: Optional[Callable[[str], dict[str, Any]]] = None
    run_answer: Optional[Callable[..., dict[str, Any]]] = None
    arrivals_after: Optional[Callable[..., dict[str, Any]]] = None
    arrivals_seen: Optional[Callable[[list[str]], dict[str, Any]]] = None
    #: The default conversation for events (owner decision, 2026-12-15;
    #: :mod:`embodiment.http.arrival_default_routes`): ``arrivals_default_get()``,
    #: ``arrivals_default_move(conversation_id)``, ``arrivals_default_new()``,
    #: ``arrivals_default_live()`` (the daemon's live conversation); each answers
    #: ``{"ok": True, "conversation_id", "exists", "live"}`` or ``{"ok": False, "code",
    #: "http_status"}``. Unbound: 503 ``arrivals-default-not-configured``.
    arrivals_default_get: Optional[Callable[[], dict[str, Any]]] = None
    #: Device voice (d8; :mod:`embodiment.http.server.ear`): ``device_ear() -> {"ok": True,
    #: "lease"}`` or ``{"ok": False, "code", "http_status"}``. Called on the relay's own
    #: request thread. Unbound (the lane off): ``GET /api/ear`` is the unknown-route 404.
    device_ear: Optional[Callable[[], dict[str, Any]]] = None
    arrivals_default_move: Optional[Callable[[str], dict[str, Any]]] = None
    arrivals_default_new: Optional[Callable[[], dict[str, Any]]] = None
    arrivals_default_live: Optional[Callable[[], dict[str, Any]]] = None
    #: ``chat_result(request_id) -> {"state": "pending"|"done"|"unknown", "result"}``:
    #: ``GET /api/chat/{request_id}``, a typed answer that outlived its request.
    chat_result: Optional[Callable[[Any], dict[str, Any]]] = None
    #: ``speak(text) -> {"ok", "audio": bytes, "content_type", "code", "http_status"}``.
    #: Runs under :attr:`ServerConfig.speak_timeout_s`.
    speak: Optional[Callable[[Any], dict[str, Any]]] = None
    #: ``clip(audio, declared_duration_s) -> {"ok", "transcript", "reply", "code",
    #: "http_status"}``. ``declared_duration_s`` is ``None`` unless the client sent a
    #: finite, non-negative ``X-Clip-Duration-S``. Runs under
    #: :attr:`ServerConfig.clip_timeout_s`; the body is already inside ``MAX_CLIP_BYTES``.
    #: A third argument, only when ``X-Conversation`` or ``X-Clip-Origin`` is sent, is
    #: the conversation id (or ``None``); a fourth, only with ``X-Clip-Origin``, is it.
    clip: Optional[Callable[..., dict[str, Any]]] = None
    #: ``library_list() -> {"items": [{id, title, kind, created_at, indexed}]}``. Each of
    #: the three library reads may answer ``{"code": "library_unavailable"}`` (503).
    library_list: Optional[Callable[[], dict[str, Any]]] = None
    #: ``library_get(item_id) -> {"item": {...}, "passages": [...]}``; an empty dict or
    #: ``None`` means no such item (404).
    library_get: Optional[Callable[[int], Optional[dict[str, Any]]]] = None
    #: ``library_search(q) -> {"hits": [...]}``. ``q`` is decoded and length-capped.
    library_search: Optional[Callable[[str], dict[str, Any]]] = None
    #: ``todos() -> {"groups": [{recording_id, title, date, items}]}``.
    todos: Optional[Callable[[], dict[str, Any]]] = None
    #: ``todo_set(todo_id, done) -> {"todo": {...} | None, "code"}``: the page's checkbox
    #: (d16); ``POST /api/todos/{id}`` with ``{"done": true|false}``.
    todo_set: Optional[Callable[[str, bool], dict[str, Any]]] = None
    #: The reading routes (embodiment#107). ``reading_list() -> {"positions": [...]}``;
    #: ``reading_next(item_id, section, paragraph)`` -> one unit or ``{"done": true}``;
    #: ``reading_heard(item_id, position) -> {"moved", "cursor"}``;
    #: ``reading_clear(item_id) -> {"cleared"}``. Any may answer ``{"error": code}``
    #: with a library code (404 / 410 / 503).
    reading_list: Optional[Callable[[], dict[str, Any]]] = None
    #: ``context_points() -> {"state", "current", "version", "points": [...], ...}``: the
    #: strip's points (D5 t20); answers from a snapshot and never chunks on the caller.
    context_points: Optional[Callable[[], dict[str, Any]]] = None
    reading_next: Optional[Callable[..., dict[str, Any]]] = None
    reading_heard: Optional[Callable[[str, Any], dict[str, Any]]] = None
    reading_clear: Optional[Callable[[str], dict[str, Any]]] = None
    #: ``conversations() -> {"conversations": [{id, title, started, last, turns, current}]}``.
    conversations: Optional[Callable[[], dict[str, Any]]] = None
    #: ``conversation(id) -> {"conversation": {...}, "turns": [...]}``; ``None`` is a 404.
    conversation: Optional[Callable[[str], Optional[dict[str, Any]]]] = None
    #: The persona and model routes (t14). ``personas() -> {"personas", "builtin_id"}``;
    #: ``persona_create(fields)`` / ``persona_update(id, fields)`` ->
    #: ``{"persona": {...}}``; ``persona_delete(id) -> {"deleted": id}``; each may answer
    #: ``{"code": <PersonaError code>}`` instead. ``models() -> {"roles", "stale",
    #: "age_s", "conversation_role"}``. Never a key or a secret in any of them.
    personas: Optional[Callable[[], dict[str, Any]]] = None
    persona_create: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None
    persona_update: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None
    persona_delete: Optional[Callable[[str], dict[str, Any]]] = None
    models: Optional[Callable[[], dict[str, Any]]] = None
    #: ``conversation_settings(conversation, persona, model, language, apply) ->
    #: {"code": None | <refusal>}``: the optional persona, model (a role name) and
    #: language of a chat, clip or new-conversation request. ``apply`` false only
    #: validates (nothing changes); a refusal is never silently ignored.
    conversation_settings: Optional[Callable[..., dict[str, Any]]] = None


@dataclass(frozen=True)
class ServerConfig:
    """Everything the surface needs. No globals, no environment reads."""

    bind: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    bind_public: bool = False
    dist_dir: Optional[Path] = None
    #: Literal secrets that must never appear in a streamed event. The install
    #: secret and the model-gateway key belong here; see the module docstring.
    redact: tuple[str, ...] = ()
    #: Whether the stream carries ``transcript``/``reply``. It does by default
    #: — the dashboard's whole point — which is why ``/events`` is guarded.
    include_speech: bool = True
    max_streams: int = DEFAULT_MAX_STREAMS
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    control_timeout_s: float = DEFAULT_CONTROL_TIMEOUT_S
    control_workers: int = DEFAULT_CONTROL_WORKERS
    #: Workers of the text routes' own pool (chat, speak, clip).
    text_workers: int = DEFAULT_TEXT_WORKERS
    chat_timeout_s: float = DEFAULT_CHAT_TIMEOUT_S
    speak_timeout_s: float = DEFAULT_SPEAK_TIMEOUT_S
    clip_timeout_s: float = DEFAULT_CLIP_TIMEOUT_S
    library_timeout_s: float = DEFAULT_LIBRARY_TIMEOUT_S
    library_item_timeout_s: float = DEFAULT_LIBRARY_ITEM_TIMEOUT_S
    library_search_timeout_s: float = DEFAULT_LIBRARY_SEARCH_TIMEOUT_S
    todos_timeout_s: float = DEFAULT_TODOS_TIMEOUT_S
    #: A run route may make two calls to the core (a read, then the send): twice the lane's
    #: deadline, plus the control slack.
    runs_timeout_s: float = DEFAULT_RUNS_TIMEOUT_S
    #: A reading call may fetch the item's ``/text``: the item read's bound.
    reading_timeout_s: float = DEFAULT_LIBRARY_ITEM_TIMEOUT_S
    text_body_max_bytes: int = TEXT_BODY_MAX_BYTES
    inlet_body_max_bytes: int = INLET_BODY_MAX_BYTES
    clip_max_bytes: int = MAX_CLIP_BYTES
    clip_read_deadline_s: float = CLIP_READ_DEADLINE_S
    access_stream_max_s: float = ACCESS_STREAM_MAX_S
    #: Epoch seconds. Injectable so a test can move the clock instead of waiting on it.
    wall_clock: Callable[[], float] = time.time
    stream_poll_s: float = DEFAULT_STREAM_POLL_S
    keepalive_s: float = DEFAULT_KEEPALIVE_S
    socket_timeout_s: float = DEFAULT_SOCKET_TIMEOUT_S


@dataclass(frozen=True)
class ServerCloseReport:
    """What :meth:`DashboardServer.shutdown` actually did."""

    already_closed: bool
    streams_closed: int
    serve_thread_stopped: bool
    elapsed_s: float
    #: Control callables still running when the deadline came. They are
    #: abandoned on daemon threads, never waited for — reported so a host can
    #: see that something of its own did not finish.
    controls_unfinished: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "already_closed": self.already_closed,
            "streams_closed": self.streams_closed,
            "serve_thread_stopped": self.serve_thread_stopped,
            "elapsed_s": self.elapsed_s,
            "controls_unfinished": self.controls_unfinished,
        }


@dataclass
class _Counters:
    """Everything :meth:`DashboardServer.status` reports as a number."""

    requests_served: int = 0
    requests_refused: int = 0
    refusals_by_code: dict[str, int] = field(default_factory=dict)
    streams_started: int = 0
    streams_finished: int = 0
    streams_refused: int = 0
    streams_disconnected: int = 0
    streams_timed_out: int = 0
    streams_expired: int = 0
    events_streamed: int = 0
    events_dropped_for_secret: int = 0
    controls_timed_out: int = 0
    controls_refused_busy: int = 0
    #: Named chats answered 202 at the route's clock and left to finish (d4).
    chats_handed_off: int = 0


@dataclass
class _Lane:
    """One bounded pool and its outstanding count (guarded by the server's lock).

    Two exist: ``control`` (start, stop, mute, status) and ``text`` (chat, speak,
    clip). Apart, so a slow typed turn can never queue the privacy mute.
    """

    name: str
    pool: ThreadPoolExecutor
    max_inflight: int
    inflight: int = 0


class _HttpServer(ThreadingHTTPServer):
    """A ``ThreadingHTTPServer`` that carries its :class:`DashboardServer`."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler: type, app: "DashboardServer") -> None:
        self.app = app
        super().__init__(address, handler)

    def handle_error(
        self, request: Any, client_address: Any
    ) -> None:  # pragma: no cover - exercised only by a handler bug
        """A handler that escaped its own try/except is recorded, not printed.

        The base class prints a traceback to stderr. A background daemon has
        nowhere useful to print, and a traceback can carry request data.
        """
        del request, client_address
        self.app._degrade("http-handler-crashed", "a request handler raised out of its own guard")
