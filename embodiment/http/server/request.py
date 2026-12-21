"""Request parsing helpers of the dashboard server."""

from __future__ import annotations

import json
import math
import os
import unicodedata
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote

from embodiment.http.server.codes import (
    _FORBIDDEN_PATH_CATEGORIES,
    _INLET_ID_RE,
    _INLET_LEVEL_RE,
    _INLET_TEXT_FIELDS,
    _MAX_PATH_CHARS,
    CLIP_AT_HEADER,
    CLIP_ORIGIN_HEADER,
    CONVERSATION_HEADER,
    INLET_TIME_MAX_CHARS,
    LANGUAGE_HEADER,
    MODEL_HEADER,
    PERSONA_HEADER,
    SETTINGS_KEYS,
)
from embodiment.http.server.util import _REFUSED


def _inlet_event(payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The relayed event a body carries, cut to its known fields; ``None`` is a bad body.

    Required, each a string: ``id`` (a token), ``source``, ``type``, ``text`` (all
    non-empty, within their bounds, valid UTF-8, with no control character in
    ``source`` or ``type``). Optional: ``level`` (one lowercase word), ``time`` (epoch
    seconds as a number, or a short string), ``run_id`` and ``conversation`` (tokens).
    Any other key is not copied. ``text`` is untrusted data; it keeps its newlines and
    is checked for length only: the store and the turn fence it.
    """
    event: dict[str, Any] = {}
    if not _inlet_token(payload.get("id")):
        return None
    event["id"] = payload["id"]
    for name, bound in _INLET_TEXT_FIELDS:
        if not _inlet_text_ok(payload.get(name), bound, control_ok=name == "text"):
            return None
        event[name] = payload[name]
    optional = (
        ("run_id", _inlet_token),
        ("conversation", _inlet_token),
        ("level", _inlet_level_ok),
        ("time", _inlet_time_ok),
    )
    for name, valid in optional:
        value = payload.get(name)
        if value is None:
            continue
        if not valid(value):
            return None
        event[name] = value
    return event


def _inlet_token(value: Any) -> bool:
    return isinstance(value, str) and _INLET_ID_RE.match(value) is not None


def _inlet_level_ok(value: Any) -> bool:
    return isinstance(value, str) and _INLET_LEVEL_RE.match(value) is not None


def _inlet_text_ok(value: Any, bound: int, *, control_ok: bool) -> bool:
    """A non-blank string within *bound* characters that encodes as UTF-8."""
    if not (isinstance(value, str) and value.strip() and len(value) <= bound):
        return False
    if not control_ok and _has_control_character(value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _inlet_time_ok(stamp: Any) -> bool:
    """An epoch-seconds number (finite, not a bool) or a short string."""
    if isinstance(stamp, bool):
        return False
    if isinstance(stamp, (int, float)):
        return math.isfinite(stamp) and stamp >= 0
    return isinstance(stamp, str) and 0 < len(stamp) <= INLET_TIME_MAX_CHARS


def _has_control_character(value: str) -> bool:
    return any(unicodedata.category(ch) in _FORBIDDEN_PATH_CATEGORIES for ch in value)


_SETTINGS_HEADERS = (
    ("persona", PERSONA_HEADER),
    ("model", MODEL_HEADER),
    ("language", LANGUAGE_HEADER),
)


def _settings_of(source: Any) -> Optional[dict[str, str]]:
    """The persona/model/language a request names, or ``None`` when one is not text.

    Absent (or ``None``) keys are left off. An empty or non-string value is a refusal
    to the caller, never a silent skip."""
    out: dict[str, str] = {}
    for key in SETTINGS_KEYS:
        value = source.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value or len(value) > 64:
            return None
        out[key] = value
    return out


def _clip_extras(headers: Any) -> tuple[Any, ...]:
    """The clip callable's arguments after the body: the declared duration, then —
    only when sent — the conversation it continues (d5), the clip's origin (d7) and
    the page's time for it (d12, epoch seconds). Trailing ones that were not sent are
    left off. The daemon checks the origin word; anything unknown is logged ``clip``."""
    tail = [
        headers.get(CONVERSATION_HEADER) or None,
        headers.get(CLIP_ORIGIN_HEADER) or None,
        _clip_at(headers.get(CLIP_AT_HEADER)),
    ]
    while tail and tail[-1] is None:
        tail.pop()
    return (_declared_duration(headers.get("X-Clip-Duration-S")), *tail)


def _clip_at(raw: Any) -> Optional[float]:
    """``X-Clip-At`` (epoch milliseconds) as epoch seconds, or None if unusable."""
    try:
        value = float(raw) / 1000.0
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _declared_duration(raw: Optional[str]) -> Optional[float]:
    """``X-Clip-Duration-S`` as a finite, non-negative float; anything else is ``None``."""
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _safe_header_value(value: str) -> str:
    """A content type with no control characters (it came from a callable)."""
    return "".join(ch for ch in value if ch.isprintable())[:100] or "audio/wav"


def _parse_muted(body: bytes) -> Optional[bool]:
    """``{"muted": bool}`` and nothing else. ``None`` means "refuse this"."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError and JSONDecodeError both derive from it
        return None
    if not isinstance(payload, dict):
        return None
    value = payload.get("muted")
    return value if isinstance(value, bool) else None


def _resolve_static(dist: Path, route: str) -> Any:
    """The file *route* names inside *dist*.

    Returns a :class:`Path` to serve, ``None`` for "no such file", or
    :data:`_REFUSED` for a path that pointed outside the directory. The check
    is done on the **real** path, after ``unquote`` and after symlinks, so
    ``%2e%2e``, ``..`` and a symlink out of ``dist`` are all one refusal.
    """
    if len(route) > _MAX_PATH_CHARS:
        return None
    try:
        decoded = unquote(route, errors="replace")
    except Exception as exc:  # noqa: BLE001  # an undecodable path names no file
        del exc
        return None
    if any(unicodedata.category(ch) in _FORBIDDEN_PATH_CATEGORIES for ch in decoded):
        return _REFUSED
    parts = [part for part in decoded.split("/") if part not in ("", ".")]
    if not parts:
        parts = ["index.html"]
    if any(part == ".." or "\\" in part for part in parts):
        return _REFUSED
    candidate = dist.joinpath(*parts)
    try:
        real_root = os.path.realpath(dist)
        real_target = os.path.realpath(candidate)
    except OSError as exc:
        del exc  # an unresolvable path is not a file we will serve
        return None
    if real_target != real_root and not real_target.startswith(real_root + os.sep):
        return _REFUSED
    resolved = Path(real_target)
    return resolved if resolved.is_file() else None
