"""The completion-parsing helpers of :mod:`embodiment.perception`."""

from __future__ import annotations

import json
from typing import Any, Optional

from embodiment.perception.common import (
    _FENCE,
    _MAX_ACK_LEN,
    _MAX_LANGUAGE_TAG,
    DEGRADED_CONTENT_ABSENT,
    DEGRADED_INTERPRETATION_EMPTY,
    DEGRADED_PAYLOAD_UNREADABLE,
    _IntakeFault,
)


def _extract_content(response: Any) -> str:
    """Pull the raw completion text out of *response*.

    Accepts a :class:`~embodiment.contract.ModelResponse`-shaped object (reads
    ``.content``) or a plain ``str`` (used as-is). Raises
    :class:`_IntakeFault` (:data:`DEGRADED_CONTENT_ABSENT`) for anything that
    yields no non-empty string — including ``None``, an empty string, or an
    object with no usable ``content``.
    """
    content = getattr(response, "content", None)
    if content is None and isinstance(response, str):
        content = response
    if not isinstance(content, str) or not content.strip():
        raise _IntakeFault(
            DEGRADED_CONTENT_ABSENT,
            f"intake produced no usable content ({type(response).__name__})",
        )
    return content


def _loads_object(raw: str) -> Optional[dict]:
    """*raw* parsed as a JSON object, or ``None`` when it is neither.

    Narrow by design: ``json.loads`` raises ``json.JSONDecodeError`` (a
    ``ValueError`` subclass) on lossy/malformed JSON, and that is the only
    failure this reads as "not a JSON object". Anything else is unforeseen and
    belongs to :func:`perceive`'s guard, not to a quiet ``None``.
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _unfence(raw: str) -> str:
    """The payload inside a markdown code fence, or *raw* unchanged.

    Handles the shape embodiment#15 found in the wild — ```` ```json\\n{…}\\n```
    ```` — plus a bare fence with no language tag, a fence the model never
    closed, and prose or whitespace around the block. Applied to MODEL OUTPUT
    ONLY: this function must never see the caller's own text, and
    ``tests/test_perception.py`` asserts that over the AST.

    The closing marker is searched for from the END, so a fence marker inside a
    string value does not truncate the payload. (A raw payload that already
    parses never reaches here at all — see :func:`_parse_json_object`.)
    """
    text = raw.strip()
    start = text.find(_FENCE)
    if start == -1:
        return raw

    body = text[start + len(_FENCE) :]
    head, newline, rest = body.partition("\n")
    if newline and _is_language_tag(head.strip()):
        body = rest

    end = body.rfind(_FENCE)
    if end != -1:
        body = body[:end]
    return body.strip() or raw


def _is_language_tag(token: str) -> bool:
    """Is *token* a fence's language tag rather than the start of the payload?

    Empty (a bare ```` ``` ````) or one short bare word (``json``, ``JSON``,
    ``json5``). Anything else is payload that began on the fence's own line and
    is kept.
    """
    if not token:
        return True
    return len(token) <= _MAX_LANGUAGE_TAG and token.isalnum()


def _parse_json_object(raw: str) -> dict:
    """Parse *raw* as a JSON object, reaching for the fence only if it must.

    The raw payload is tried FIRST, so every completion that parses today parses
    identically — including one whose string values contain a fence marker.
    Only when that fails is :func:`_unfence` applied. Neither reading is a JSON
    object ⇒ :class:`_IntakeFault` (:data:`DEGRADED_PAYLOAD_UNREADABLE`).
    """
    data = _loads_object(raw)
    if data is None:
        data = _loads_object(_unfence(raw))
    if data is None:
        raise _IntakeFault(
            DEGRADED_PAYLOAD_UNREADABLE,
            "intake response is not a JSON object, fenced or bare",
        )
    return data


def _extract_fields(data: dict) -> dict:
    """The allowlisted read of *data* into ContextPacket's non-``original`` fields.

    This is the ENTIRE verbatim-invariant enforcement: only the five keys in
    :data:`_KNOWN_FIELDS` are ever read from a completion's parsed JSON.
    ``data.get("original", ...)`` does not appear anywhere in this function —
    a hostile completion that includes an ``"original"`` key (a spoofed
    rewrite, a prompt-injection payload, a near-miss paraphrase, anything)
    is read here and then simply never looked at again.
    """
    return {
        "interpretation": _coerce_text(data.get("interpretation")),
        "confidence": _coerce_confidence(data.get("confidence")),
        "task_type": _coerce_text(data.get("task_type")),
        "omissions": _coerce_omissions(data.get("omissions")),
        "ack": _coerce_ack(data.get("ack")),
    }


def _coerce_text(value: Any) -> str:
    """Coerce a raw string field, reading an explicit JSON ``null`` as absent.

    ``str(None)`` is the string ``"None"`` — a five-character interpretation
    that reads as an answer, passes :func:`_require_interpretation`, and lands
    in a packet claiming health. A model that answers ``"interpretation": null``
    is telling the host it has nothing; ``""`` is what that means here, and it
    degrades like every other unreadable interpretation.
    """
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _require_interpretation(fields: dict) -> None:
    """Raise when the parsed payload carries no reading of the request.

    embodiment#15's defect 2. The other four fields are genuinely optional — a
    model may decline to guess a ``task_type``, or see no omissions — but an
    intake with no interpretation has perceived nothing, and returning it as a
    clean packet is the "appears attentive and is not" failure C3 exists to
    prevent. It degrades to the same shape every other fault does rather than
    handing back a partial packet, so a host has ONE degraded shape to read.
    """
    if not fields["interpretation"].strip():
        raise _IntakeFault(
            DEGRADED_INTERPRETATION_EMPTY,
            "intake payload parsed but carries no interpretation",
        )


def _coerce_confidence(value: Any) -> float:
    """Best-effort float coercion; a value that cannot be parsed degrades to 0.0."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _coerce_omissions(value: Any) -> list:
    """Coerce a raw ``omissions`` payload: list/tuple -> list[str], str -> [str],
    anything else (``None``, a number, a dict) -> ``[]``."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value]
    return []


def _coerce_ack(value: Any) -> Optional[str]:
    """Coerce a raw ``ack`` payload: a non-string, or empty/whitespace-only
    string, degrades to ``None``; a usable string is stripped and hard-capped."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped[:_MAX_ACK_LEN]


def _token_total(response: Any) -> Optional[int]:
    """Sum ``prompt_tokens``/``completion_tokens`` off *response* when present.

    ``None`` when neither is reported (a plain ``str`` response, or an object
    with no token attributes) — never estimated, mirroring the token-honesty
    rule the rest of the contract already holds.
    """
    prompt = getattr(response, "prompt_tokens", None)
    completion = getattr(response, "completion_tokens", None)
    if prompt is None and completion is None:
        return None
    return int(prompt or 0) + int(completion or 0)
