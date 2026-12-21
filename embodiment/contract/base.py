"""Contract constants and coercion helpers (moved unchanged from :mod:`embodiment.contract`)."""

from __future__ import annotations

from typing import Any, Optional

# TaskResult.status values.
OK = "ok"


ERROR = "error"


INCOMPLETE = "incomplete"


# Sentinel assigned to TaskResult.summary when a work item ended without calling
# ``finish`` and produced no substantive model content. Callers compare
# ``result.summary == NO_RESULT_PRODUCED`` to detect the empty case without
# string-matching a step-count fallback such as "completed in N step(s)".
# The loop is responsible for assigning this value; the contract owns the stable
# string so every seam and every caller share one importable reference.
#
# The value is a deliberately machine-oriented marker (sentinel affixes + a
# token unlikely in prose) rather than a plain-English phrase: the sentinel
# lives in ``summary``, a free-form *model text* field, so if it read like
# normal output the model could legitimately emit it as its last substantive
# content and a caller would misclassify a real result as the empty case.
#
# The spelling is FROZEN at the value colleague 1.52.1 already writes into its
# artifacts. It is a wire value, not an import: keeping it byte-identical is
# what lets an artifact written before the extraction still read back as the
# empty case afterwards. Renaming it would silently reclassify old artifacts.
NO_RESULT_PRODUCED = "__COLLEAGUE_NO_RESULT_PRODUCED__"


# Conventional ``SensesBlock.chat`` entry ``"kind"`` values: the ONE closed
# vocabulary every surface draws from — ``"talk"`` (implied when the key is
# absent), ``"ack"`` (the intake acknowledgment), ``"update"`` (a proactive
# progress narration), and ``"clarify"`` (a clarifying question/answer exchange
# before dispatch). No surface may grow its own record schema; import this
# constant rather than re-typing the literal strings.
SENSES_CHAT_KINDS: tuple[str, ...] = ("talk", "ack", "update", "clarify")


#: Hard cap on ``ContextPacket.ack`` length.
_MAX_ACK_LEN = 500


def _coerce_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    """Best-effort ``int`` coercion; ``default`` when the value cannot be parsed.

    Malformed structured payloads read back from an artifact degrade rather than
    abort a whole ``from_dict`` call — the never-raises stance every coercion in
    this module shares.
    """
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Best-effort ``float`` coercion; ``default`` when the value cannot be parsed."""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_sequence(value: Any) -> list[Any]:
    """Return ``value`` as a list when it is list-shaped, else an empty list.

    Guards the ``for entry in raw`` loops below: a malformed artifact may carry
    a scalar (or ``None``) where a list belongs, and iterating that raises
    ``TypeError`` — or, worse, a bare string iterates per character. Neither may
    abort a whole ``from_dict``.
    """
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _coerce_omissions(value: Any) -> list[str]:
    """Coerce a raw ``omissions`` payload read back from an artifact.

    A malformed artifact's ``omissions`` may be missing, ``None``, a non-string
    scalar (e.g. an int), or a bare string — none of those should crash or
    misbehave (a bare string would otherwise iterate per character). A
    list/tuple becomes ``[str(x) for x in value]``; a bare string becomes a
    single-element list; anything else (``None``, a number, a dict) becomes
    ``[]`` — tolerant of a malformed artifact, never raises.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value]
    return []


def _coerce_ack(value: Any) -> Optional[str]:
    """Coerce a raw ``ack`` payload read back from an artifact.

    A non-string value (e.g. a number or dict from a malformed artifact)
    degrades to ``None`` rather than raising downstream in a renderer doing
    ``(ack or "").strip()``. A string is stripped of surrounding whitespace and
    hard-capped to :data:`_MAX_ACK_LEN` characters; an empty/whitespace-only
    result degrades to ``None`` — no usable ack is simply absent.
    """
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped[:_MAX_ACK_LEN]


def _coerce_acceptance_outcomes(raw: Any) -> Optional[list[dict[str, Any]]]:
    """Coerce a raw ``acceptance_outcomes`` payload read back from an artifact.

    ``None`` in, ``None`` out (no acceptance criteria were set — the common
    case). When a list is present, each entry is expected to be a
    ``{"criterion": str, "met": bool, "evidence": str}`` mapping; a malformed
    (non-dict) entry is dropped rather than raising.

    A non-list, non-``None`` payload also degrades to ``None``: the carve
    hardens the one latent raise-path in the original (a scalar payload made
    ``for entry in raw`` raise ``TypeError``, contradicting the never-raises
    stance the docstring already claimed).
    """
    if raw is None or not isinstance(raw, (list, tuple)):
        return None
    outcomes: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        outcomes.append(
            {
                "criterion": str(entry.get("criterion", "")),
                "met": bool(entry.get("met", False)),
                "evidence": str(entry.get("evidence", "")),
            }
        )
    return outcomes
