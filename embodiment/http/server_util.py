"""Small helpers of the dashboard server."""

from __future__ import annotations

import ipaddress
import json
from typing import Any, Optional
from urllib.parse import unquote

from embodiment.cli._errors import EXIT_USER_ERROR, CliError
from embodiment.daemon.history import TURN_REF_FIELD, valid_ref
from embodiment.http.server_codes import (
    CONVERSATIONS_ROUTE,
    LIBRARY_GONE_CODE,
    LIBRARY_ID_MAX_DIGITS,
    LIBRARY_NOT_CONFIGURED_CODE,
    LIBRARY_NOT_FOUND_CODE,
    LIBRARY_QUERY_MAX_CHARS,
    LIBRARY_ROUTE,
    LIBRARY_UNAVAILABLE_CODE,
    READING_INDEX_MAX_DIGITS,
    TODOS_ROUTE,
    TODOS_UNAVAILABLE_CODE,
)


def _guard_status(guard: Any) -> dict[str, Any]:
    """The guard's own status (Access counters), or nothing for a guard without one."""
    status = getattr(guard, "status", None)
    if not callable(status):
        return {}
    try:
        value = status()
    except Exception:  # noqa: BLE001  # a status read never fails the snapshot
        return {}
    return value if isinstance(value, dict) else {}


def is_loopback_address(address: str) -> bool:
    """Whether *address* is unambiguously loopback, with no name resolution.

    ``localhost`` and any literal ``ipaddress`` calls loopback qualify.
    Anything else — a wildcard, a LAN address, a hostname — does not, because
    a name whose answer this module would have to look up is a name whose
    answer can change between the check and the bind.
    """
    value = str(address).strip().lower()
    if value in {"localhost", "localhost.localdomain"}:
        return True
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return bool(ipaddress.ip_address(value).is_loopback)
    except ValueError:
        return False


def resolve_bind(address: str, *, bind_public: bool) -> str:
    """The address to bind, or a :class:`CliError` naming the flag that allows it.

    The one place in this module that raises: it runs before anything is
    listening, on the CLI's own path, and refusing to start is the correct
    answer to "expose this to the network?" asked implicitly.
    """
    if bind_public or is_loopback_address(address):
        return address
    raise CliError(
        code=EXIT_USER_ERROR,
        message=(
            f"refusing to bind {address!r}: it is not a loopback address, so the "
            "dashboard, the event stream (which carries the transcript) and the "
            "control API would be reachable from the network"
        ),
        remediation=(
            "bind 127.0.0.1 (the default), or pass --bind-public to accept that "
            "the install secret, the Host/Origin allow-list and Cloudflare Access "
            "are the only things in front of this daemon"
        ),
    )


_REFUSED = object()


def redaction_forms(secrets: Any) -> tuple[str, ...]:
    """Every literal spelling *secrets* can take inside a serialised event.

    Round 3 review: the filter compared the RAW secret against
    ``Event.to_json()``. A secret containing ``"`` or ``\\`` is escaped in the
    payload — ``he"llo`` is written ``he\\"llo`` — so the raw substring never
    appeared and the event streamed out intact. Both spellings are checked
    now. ``json.dumps(secret)[1:-1]`` is the string as JSON would write it,
    with the surrounding quotes stripped; it is only added when it differs, so
    an ordinary key stays one comparison.

    ``Bus`` serialises with ``ensure_ascii=False`` and this helper's encoded
    form is ASCII-escaped, which is why both are kept rather than one: they
    are the two spellings a non-ASCII secret can arrive in.
    """
    forms: list[str] = []
    for secret in secrets or ():
        text = str(secret)
        if not text:
            continue
        forms.append(text)
        try:
            encoded = json.dumps(text)[1:-1]
        except (TypeError, ValueError):
            continue
        if encoded != text:
            forms.append(encoded)
    return tuple(forms)


#: How a refused mark is answered (review of PR #103): a save that failed is not a
#: success the page could keep showing, and a malformed id is the caller's error.
#: ``todos()`` codes that are refusals, not a list: the page shows the code (c22).
_TODOS_READ_REFUSALS: dict[str, tuple[int, str]] = {
    TODOS_UNAVAILABLE_CODE: (503, "the to-dos could not be read from the library"),
    LIBRARY_NOT_CONFIGURED_CODE: (503, "the to-dos come from the library, not configured here"),
}


#: A library read the daemon could not answer from the library (embodiment#107).
_LIBRARY_READ_REFUSALS: dict[str, tuple[int, str]] = {
    LIBRARY_UNAVAILABLE_CODE: (503, "the library could not be reached"),
}


#: The reader's declared codes (daemon/reading.py) as ``(status, code, message)``.
_READING_ERRORS: dict[str, tuple[int, str, str]] = {
    LIBRARY_NOT_FOUND_CODE: (404, LIBRARY_NOT_FOUND_CODE, "no such library item"),
    LIBRARY_GONE_CODE: (410, LIBRARY_GONE_CODE, "the item has left the library"),
    LIBRARY_UNAVAILABLE_CODE: (503, LIBRARY_UNAVAILABLE_CODE, "the library could not be reached"),
}


_TODO_REFUSALS: dict[str, tuple[int, str, str]] = {
    "todo-unknown": (404, "todo-unknown", "no such to-do"),
    "todo-bad-request": (400, "todo-bad-request", "not a to-do id"),
    "todo-not-saved": (503, "todo-not-saved", "the to-do's state could not be saved"),
}


def _is_library_route(route: str) -> bool:
    """The guarded reads (the library, the to-dos, the history), and marking a to-do."""
    if route in (LIBRARY_ROUTE, TODOS_ROUTE, CONVERSATIONS_ROUTE):
        return True
    return route.startswith((LIBRARY_ROUTE + "/", CONVERSATIONS_ROUTE + "/", TODOS_ROUTE + "/"))


def _parse_reading_indexes(path: str) -> Optional[tuple[Optional[int], Optional[int]]]:
    """``(section, paragraph)`` from a ``next`` request's query; each ``None`` when absent.

    ``None`` overall for a repeated, unknown or non-digit parameter."""
    _route, _sep, rest = path.partition("?")
    rest = rest.split("#", 1)[0]
    found: dict[str, Optional[int]] = {"section": None, "paragraph": None}
    if not rest:
        return None, None
    seen: set[str] = set()
    for pair in rest.split("&"):
        name, _eq, value = pair.partition("=")
        if name not in found or name in seen:
            return None
        seen.add(name)
        if not (value.isascii() and value.isdigit()) or len(value) > READING_INDEX_MAX_DIGITS:
            return None
        found[name] = int(value)
    return found["section"], found["paragraph"]


def _parse_item_id(segment: str) -> Optional[int]:
    """``{id}`` from a library path: percent-decoded, ASCII digits only, length-capped."""
    try:
        text = unquote(segment, errors="strict") if segment.isascii() else ""
    except UnicodeDecodeError:
        return None
    if not text.isascii() or not text.isdigit() or len(text) > LIBRARY_ID_MAX_DIGITS:
        return None
    return int(text)


def _parse_query(path: str) -> Optional[str]:
    """``q`` from the request path's query string, or ``None`` when absent, empty,
    repeated, undecodable or over :data:`LIBRARY_QUERY_MAX_CHARS`."""
    _route, _sep, rest = path.partition("?")
    rest = rest.split("#", 1)[0]
    values = [pair[2:] for pair in rest.split("&") if pair.startswith("q=")]
    if len(values) != 1 or len(values[0]) > LIBRARY_QUERY_MAX_CHARS * 12:
        return None
    try:
        text = unquote(values[0].replace("+", " "), errors="strict").strip()
    except UnicodeDecodeError:
        return None
    if not text or len(text) > LIBRARY_QUERY_MAX_CHARS or not text.isprintable():
        return None
    return text


def _turn_marks(result: dict[str, Any]) -> dict[str, Any]:
    """A typed turn's marks for a text route's 200: ``turn_serial`` (int or null) and
    ``turn_ref`` (the turn's reference, which a run-claim correction names, or null)."""
    number = result.get("turn_serial")
    usable = isinstance(number, int) and not isinstance(number, bool)
    ref = result.get(TURN_REF_FIELD)
    return {
        "turn_serial": number if usable else None,
        TURN_REF_FIELD: ref if valid_ref(ref) else None,
    }


def _under(route: str, base: str) -> bool:
    """Is *route* the base route or below it?"""
    return route == base or route.startswith(base + "/")


def _safe_token(kind: object) -> str:
    """A restricted token: an SSE event name, or a control's label in a record.

    One sanitiser for both (lesson 8). An SSE event name that could carry a
    newline would inject a frame; a label that could carry anything at all
    would be the one attacker-shaped string in an otherwise fixed reason. Both
    are ``[A-Za-z0-9._-]`` and capped.
    """
    text = str(kind)
    return (
        "".join(character for character in text if character.isalnum() or character in "._-")[:40]
        or "event"
    )


def _parse_object(body: bytes) -> Optional[dict[str, Any]]:
    """A JSON object, or ``None`` ("refuse this")."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None
