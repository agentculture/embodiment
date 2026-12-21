"""The dashboard server's routes, headers and error codes."""

from __future__ import annotations

import re

from embodiment.arrivals import store as arrivals_store
from embodiment.http import guard as guard_module

#: Longest search query accepted, in characters. A **judgement call**: a spoken-length
#: question, far under what an embedder takes.
LIBRARY_QUERY_MAX_CHARS = 200


#: Longest item id accepted, in digits (a SQLite-sized integer fits in 18).
LIBRARY_ID_MAX_DIGITS = 12


#: The library has no callable bound (or the daemon has no library).
LIBRARY_NOT_CONFIGURED_CODE = "library-not-configured"


#: The to-do callable is not bound.
MEMORY_UNAVAILABLE_CODE = "memory-unavailable"


#: The to-dos' library source could not be read (embodiment#105, c22): the daemon's
#: ``todos()`` answers it as ``code`` and the route refuses with 503, never an empty list.
TODOS_UNAVAILABLE_CODE = "library_unavailable"


#: The library could not answer a catalog, reader or search read (embodiment#107): the
#: daemon answers it as ``code`` and the route refuses with 503.
LIBRARY_UNAVAILABLE_CODE = "library_unavailable"


#: A library path or query was malformed.
LIBRARY_BAD_REQUEST_CODE = "library-bad-request"


#: No library item has that id.
LIBRARY_NOT_FOUND_CODE = "library-item-not-found"


#: A callable answered a shape the contract does not allow.
LIBRARY_BAD_SHAPE_CODE = "library-bad-shape"


MALFORMED_MESSAGE = "the answer was malformed"


LIBRARY_ROUTE = "/api/library"


LIBRARY_SEARCH_ROUTE = "/api/library/search"


TODOS_ROUTE = "/api/todos"


#: Reading aloud, a unit at a time (embodiment#107): the library's text, never a model.
READING_ROUTE = "/api/reading"


CONTEXT_POINTS_ROUTE = "/api/context/points"


_READING_ID = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")


#: Longest ``section`` / ``paragraph`` accepted, in digits.
READING_INDEX_MAX_DIGITS = 9


#: The saved item left the library (410) or never was in it (404).
LIBRARY_GONE_CODE = "library-item-gone"


#: The history pane (operator, 2026-10-24): read-only, from the session logs.
CONVERSATIONS_ROUTE = "/api/conversations"


CONVERSATION_NOT_FOUND_CODE = "conversation-not-found"


#: The clip route's way to name the conversation a recorded question continues.
CONVERSATION_HEADER = "X-Conversation"


#: The page's word for a clip: ``recorded`` (its mic) or ``uploaded`` (a file); d7.
CLIP_ORIGIN_HEADER = "X-Clip-Origin"


#: The page's claim of when the clip was recorded (or the file's date), epoch ms; d12.
CLIP_AT_HEADER = "X-Clip-At"


HISTORY_NOT_CONFIGURED_CODE = "history-not-configured"


#: How long an Access-admitted stream may stay open when the verifier reported no
#: ``exp``. Conservative by choice: an assertion of unknown lifetime is not trusted to
#: outlive a few minutes; the cost of closing early is one reconnect, which presents a
#: fresh assertion. A **judgement call**.
ACCESS_STREAM_MAX_S = 300.0


#: Largest chunk read from a clip body at a time.
_CLIP_CHUNK_BYTES = 64 * 1024


#: ``Content-Length`` was absent (or the body is chunked) on a route that must know the
#: size before reading.
LENGTH_REQUIRED_CODE = "http-length-required"


#: The 404 text for a path under /api that names no route.
UNKNOWN_ROUTE_TEXT = "no such API route"


GET_ONLY_TEXT = "this route is GET only"


#: A text/clip route answered a refusal from the text layer (the layer recorded why).
TEXT_REFUSED_CODE = "http-text-route-refused"


#: Why a stream ended at its assertion's expiry (a frame comment, not a fault).
STREAM_EXPIRED_REASON = "session-expired"


#: Distinct degradation codes kept with their first occurrence. Same bound and
#: same reasoning as :mod:`embodiment.bus`: generous for this module's own
#: fixed vocabulary, closed against a client that could invent codes.
MAX_DEGRADATION_CODES = 64


#: ``web/dist`` is missing, or is not a directory: no dashboard is built.
NO_DASHBOARD_CODE = "http-no-dashboard"


#: A control route was called and the daemon has not bound its callable.
CONTROL_UNBOUND_CODE = "http-control-unbound"


#: A bound control callable raised.
CONTROL_FAILED_CODE = "http-control-failed"


#: A control callable did not return within :attr:`ServerConfig.control_timeout_s`.
#: The request is answered; the callable is abandoned, not killed.
CONTROL_TIMEOUT_CODE = "http-control-timeout"


#: :data:`MAX_CONTROL_INFLIGHT` control calls are already outstanding — which
#: is what a wedged control looks like after a few retries.
CONTROL_BUSY_CODE = "http-control-busy"


#: The body was absent, was not JSON, or did not match the route's contract.
BAD_REQUEST_CODE = "http-bad-request"


#: ``Content-Length`` exceeded :attr:`ServerConfig.max_body_bytes`.
BODY_TOO_LARGE_CODE = "http-body-too-large"


#: :attr:`ServerConfig.max_streams` streams are already open.
TOO_MANY_STREAMS_CODE = "http-too-many-streams"


#: An event's serialised form contained a configured secret. Dropped.
SECRET_IN_STREAM_CODE = "http-secret-in-stream"  # nosec B105 - a code, not a secret


#: A stream ended on a write error that was not an ordinary disconnect.
STREAM_FAILED_CODE = "http-stream-failed"


#: A stream write blocked past the socket timeout: the client is connected and
#: has stopped reading. Distinct from a disconnect, which is ordinary and is
#: only counted — this one means a dashboard is wedged, which a host would
#: otherwise see as a healthy-looking stream that has quietly stopped.
STREAM_WRITE_TIMEOUT_CODE = "http-stream-write-timeout"


#: A static path pointed outside ``web/dist`` (traversal, or an escaping
#: symlink). Refused, never served.
STATIC_REFUSED_CODE = "http-static-refused"


#: A file inside ``web/dist`` exists and could not be read.
STATIC_UNREADABLE_CODE = "http-static-unreadable"


#: ``/events`` was requested and no event bus is wired in.
NO_BUS_CODE = "http-no-event-bus"


#: What is served when no dashboard is built. Deliberately plain text and
#: deliberately a 200: the surface is up, the dashboard is simply not built.
NO_DASHBOARD_PAGE = (
    "embodiment: no dashboard is built.\n\n"
    "This daemon is running and its API is up, but there is no web/dist to "
    "serve. The dashboard is a separate build; the state is recorded as "
    f"{NO_DASHBOARD_CODE} and shown by 'embodiment status'.\n"
)


#: Content types served for the extensions a built dashboard actually has.
#: An unknown extension is served as an opaque download rather than guessed
#: at, and every response carries ``X-Content-Type-Options: nosniff``.
_JSON_CONTENT_TYPE = "application/json; charset=utf-8"


_CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": _JSON_CONTENT_TYPE,
    ".webmanifest": "application/manifest+json",
    ".map": _JSON_CONTENT_TYPE,
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/vnd.microsoft.icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


_DEFAULT_CONTENT_TYPE = "application/octet-stream"


#: Unicode categories that may not appear in a request path. Same set as the
#: guard's: a NUL, a newline or a bidi override in a path is not a filename.
_FORBIDDEN_PATH_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


#: Longest request path this module will even classify.
_MAX_PATH_CHARS = 2048


#: The SSE route. Under ``/api/`` like every other non-static route, agreed
#: with the dashboard (task t17), which connects to exactly this path.
STREAM_ROUTE = "/api/events"


STATUS_ROUTE = "/api/status"


CHAT_ROUTE = "/api/chat"


#: The page's chat request id (mirrors the daemon's ``CHAT_REQUEST_ID_RE``).
_CHAT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")


_CHAT_RESULT_STATES = ("pending", "done", "unknown")


CHAT_RESULTS_NOT_CONFIGURED_CODE = "chat-results-not-configured"


#: A chat named by ``request_id`` outran the route's clock: answered ``202`` with this
#: state, never a degradation, because the turn runs on and is kept by that id (d4).
CHAT_PENDING_STATE = "pending"


SPEAK_ROUTE = "/api/speak"


#: Set on a /api/speak answer whose audio stopped short of the text (a cap or a deadline).
SPEAK_TRUNCATED_HEADER = "X-Speak-Truncated"


CLIP_ROUTE = "/api/clip"


PERSONAS_NOT_CONFIGURED_CODE = "personas-not-configured"


_TEXT_ROUTES = (CHAT_ROUTE, SPEAK_ROUTE, CLIP_ROUTE)


#: End the live conversation and start a new one (operator, 2026-10-24).
NEW_CONVERSATION_ROUTE = "/api/conversation/new"


#: The event inlet (D5 t14): one relayed event per POST, never the operator's words.
#: The guard owns the path and the credential; this is the same constant.
INLET_ROUTE = guard_module.INLET_ROUTE


#: The inlet's body bound. **A number chosen here, not taken from the spec**, which
#: states no size: a text of INLET_TEXT_MAX_CHARS characters at four bytes each, plus
#: the other fields and the JSON around them, rounded up. Over it: 413 on
#: :data:`BODY_TOO_LARGE_CODE`, refused before the body is read.
INLET_BODY_MAX_BYTES = 24576


#: The longest event text the inlet accepts, in characters. **Chosen by the arrivals
#: store**, not in the spec: a notice of what happened, not a document. One number, read
#: here from the store that keeps the text, so what the route accepts is kept whole.
INLET_TEXT_MAX_CHARS = arrivals_store.MAX_TEXT_CHARS


#: The longest event source or type. **Chosen here.**
INLET_NAME_MAX_CHARS = 200


#: An event's id (and its optional run and conversation ids): a token, never free text.
_INLET_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,160}\Z")


#: An event's level: one lowercase word. The set of levels is the relay's to define.
_INLET_LEVEL_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")


#: The longest ``time`` string (an RFC 3339 stamp is 35 characters).
INLET_TIME_MAX_CHARS = 64


#: A relayed event's body had a missing or malformed field.
INLET_BAD_EVENT_CODE = "inlet-bad-event"


#: The text-bearing fields of a relayed event, each a string within a bound.
_INLET_TEXT_FIELDS = (
    ("source", INLET_NAME_MAX_CHARS),
    ("type", INLET_NAME_MAX_CHARS),
    ("text", INLET_TEXT_MAX_CHARS),
)


PERSONAS_ROUTE = "/api/personas"


MODELS_ROUTE = "/api/models"


#: Optional per-request settings (t14): body keys on chat / new-conversation, headers on clip.
PERSONA_HEADER = "X-Persona"


MODEL_HEADER = "X-Model"


LANGUAGE_HEADER = "X-Language"


SETTINGS_KEYS = ("persona", "model", "language")


#: The HTTP status of each refusal a persona or settings callable may answer by code.
_PERSONA_STATUS = {
    "not_found": 404,
    "builtin_read_only": 409,
    "exists": 409,
    "too_many": 409,
    "save_failed": 503,
    "unknown_persona": 400,
    "unknown_model": 400,
    "bad_language": 400,
    "conversation-not-found": 404,
}


#: A turn held the conversation for the whole wait: nothing was ended.
CONVERSATION_BUSY_CODE = "conversation-busy"


_CONTROL_ROUTES = (
    "/api/voice/start",
    "/api/voice/stop",
    "/api/mic/mute",
    NEW_CONVERSATION_ROUTE,
) + _TEXT_ROUTES
