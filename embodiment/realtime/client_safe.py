"""The realtime ears' sanitisers and response-body readers.

Moved out of :mod:`embodiment.realtime.client` (which re-exports every name
here) to keep that module under the line cap; the sections below are the
parts of its design record that describe this code.


The secret
----------
The bearer key rides one HTTP header on one handshake and reaches nothing
else. It is absent from the connect URL, from every degradation record, from
``repr`` of the config and of the ears, and from :meth:`status`. A server that
echoes it back inside a refusal body gets it redacted out on the way into the
record by :func:`_safe`, which every reason string passes through last.

Two sanitisers, and which one owns what
-----------------------------------------
They are not alternatives and neither is a fallback for the other.

* **An exception never becomes text here.**
  :func:`~embodiment.safe_reason.describe_exception` builds every
  exception-derived reason, and it never reads the message at all — class name,
  bounded cause chain, ``errno`` name, integer status, message *length* and an
  8-hex fingerprint, and nothing else. The reason this module in particular
  needs it is concrete rather than theoretical: this seam's exceptions come
  from a JSON/HTTP transport, and transports quote their input back. A
  ``ConnectionClosedError`` can carry the peer's close reason and a decoder
  error can carry the frame — on this wire, a frame is a **transcript**.
  ``str(exc)`` here would put what somebody said into the degradation ledger.
* **Everything else goes through** :func:`_safe`. A gateway's refusal *body* is
  not an exception, so it stays on that belt: redact the key, collapse
  newlines, strip control characters, truncate.

:func:`_safe` also runs over the finished description, because
:meth:`_record` sanitises uniformly — belt over braces, never instead of them.
What is forbidden is the inverse: ``_safe(str(exc))``, which would be a filter
guessing which substring is speech.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from embodiment.realtime.client_codes import _MAX_REASON_LEN, REDACTED

# ── sanitising ───────────────────────────────────────────────────────────────


def _safe(text: object, key: str = "") -> str:
    """The ONE sanitiser every reason string goes through.

    Redacts the bearer key, collapses newlines (a record is one line), strips
    control characters that would let a hostile body forge log structure, and
    truncates. Never returns ``None`` and never raises.
    """
    try:
        value = text if isinstance(text, str) else str(text)
    except Exception:  # pragma: no cover - a __str__ that raises
        return "unprintable"
    if key:
        value = value.replace(key, REDACTED)
    value = "".join(" " if ch < " " or ch == "\x7f" else ch for ch in value)
    value = " ".join(value.split())
    if len(value) > _MAX_REASON_LEN:
        value = value[:_MAX_REASON_LEN] + "..."
    return value


def _peer_origin(body: Mapping[str, Any]) -> str:
    """The referral a gateway attaches to a declared-off lane, or ``""``."""
    error = body.get("error")
    if isinstance(error, Mapping):
        hosted = error.get("hosted_by")
        if isinstance(hosted, str):
            return hosted
    hosted = body.get("hosted_by")
    return hosted if isinstance(hosted, str) else ""


def _error_code(body: Mapping[str, Any]) -> str:
    error = body.get("error")
    if isinstance(error, Mapping):
        code = error.get("code") or error.get("type")
        if isinstance(code, str):
            return code
    return ""


def _error_message(body: Mapping[str, Any]) -> str:
    error = body.get("error")
    if isinstance(error, Mapping):
        message = error.get("message")
        if isinstance(message, str):
            return message
    return ""


def _as_json_object(raw: object) -> dict[str, Any]:
    """Best-effort JSON object from a response body. ``{}`` on anything else."""
    try:
        if isinstance(raw, (bytes, bytearray, memoryview)):
            raw = bytes(raw).decode("utf-8", "replace")
        parsed = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
