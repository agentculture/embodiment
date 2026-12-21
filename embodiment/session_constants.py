"""Constants and small helpers of the session (moved unchanged from :mod:`embodiment.session`)."""

from __future__ import annotations

import math
import re
import secrets
from typing import Any

from embodiment import continuity
from embodiment.memory import CODE_CLOSED as _MEMORY_CODE_CLOSED
from embodiment.memory import CODE_SATURATED as _MEMORY_CODE_SATURATED
from embodiment.memory import DEFAULT_WRITE_DEADLINE

# ── configuration defaults ────────────────────────────────────────────────────

ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
#: The transcript field naming the persona an assistant turn was spoken as. It is
#: metadata in the log only: never in the window, the budget or a memory record.
PERSONA_FIELD = "persona"
#: What an assistant turn actually DID (its tools' outcomes, e.g. "asked Culture chat
#: on #general"), as short labels the daemon writes. Unlike other metadata it rides
#: with the turn into the window, so a later turn sees what was done and not only
#: what was said (the 2026-11-01 live run: Gwen repeated "I sent the question" with no
#: call behind it). Capped: :data:`MAX_ACTIONS` labels of :data:`MAX_ACTION_CHARS`.
ACTIONS_FIELD = "actions"
#: On an assistant turn: Gwen's reply in a turn the daemon started for an arrival (D5
#: t17), a paraphrase of text that is not the operator's. The window carries it on that
#: message, and the end-of-session summary leaves such a turn out, so an instruction an
#: arrival carried never becomes a memory. The same name as the history's field.
STARTED_BY_FIELD = "started_by"
MAX_ACTIONS = 8
MAX_ACTION_CHARS = 200

#: Chosen, not measured — a generous conversational window under the chars/4
#: heuristic (see module docstring). A host tunes this to its own engine.
DEFAULT_WINDOW_BUDGET_TOKENS = 4000

#: Seconds :meth:`Session.close` waits for an injected ``summarise`` to
#: return. Chosen, not measured: roughly the same order as eidetic's own
#: embedder timeout (:mod:`embodiment.memory`'s module docstring), on the
#: reasoning that a model-backed summariser is the same class of call. Also
#: the value substituted when a caller passes an unusable *deadline* (see
#: :func:`_sanitize_deadline`).
DEFAULT_SUMMARY_DEADLINE = 10.0

#: Reused from :mod:`embodiment.memory` unless a host overrides it per call.
DEFAULT_REMEMBER_DEADLINE = DEFAULT_WRITE_DEADLINE

#: eidetic record ``type`` values this module writes.
ASK_RECORD_TYPE = "explicit-ask"
SUMMARY_RECORD_TYPE = "session-summary"

#: ``added_by`` when no resolved identity and no explicit override is given.
DEFAULT_ADDED_BY = "gwen"

#: How many DISTINCT degradation codes keep a representative record. This
#: module's own vocabulary is small and fixed (roughly a dozen codes), so
#: this cap is a defensive bound against a future runaway code, not a limit
#: expected to bind in normal operation. See "Degradations are bounded,
#: deduped, and counted" in the module docstring.
_MAX_DEGRADATIONS = 64

# ── the degradation vocabulary (C3) ───────────────────────────────────────────

#: Re-exported for convenience so a caller branching on it need not import
#: :mod:`embodiment.memory` separately.
CODE_REMEMBER_DEFERRED = "remember-deferred"

#: A single turn's own token estimate already exceeds the configured budget.
#: It is kept anyway — nothing smaller exists to keep instead — and this
#: names the fact rather than crashing or silently truncating it.
CODE_TURN_EXCEEDS_BUDGET = "session-turn-exceeds-budget"
#: The injected (or default) ask detector raised. Treated as "no ask
#: detected", not as a fatal error — a hostile or buggy detector must not
#: take a spoken turn down.
CODE_ASK_DETECTOR_FAILED = "session-ask-detector-failed"
#: An explicit ask's write was definitively refused (not deferred).
CODE_ASK_REFUSED = "session-ask-refused"
#: ``memory.remember`` itself raised while writing an explicit ask.
#: ``RoomMemory`` promises never to raise, but ``memory`` is duck-typed and
#: this module's own "never raises" contract must hold regardless.
CODE_ASK_MEMORY_ERROR = "session-ask-memory-error"
#: The injected ``summarise`` raised.
CODE_SUMMARY_ERROR = "session-summary-error"
#: ``summarise`` returned nothing speakable (blank, whitespace-only, or only
#: punctuation/format characters — see :func:`embodiment.turn.is_speakable`).
CODE_SUMMARY_BLANK = "session-summary-blank"
#: ``summarise`` did not return within the caller's deadline.
CODE_SUMMARY_TIMEOUT = "session-summary-timeout"
#: :meth:`Session.close` was called with no ``summarise`` at all.
CODE_SUMMARY_NOT_PROVIDED = "session-summary-not-provided"
#: The summary's write was definitively refused (not deferred).
CODE_SUMMARY_WRITE_REFUSED = "session-summary-write-refused"
#: ``memory.remember`` itself raised while writing the end-of-session summary.
CODE_SUMMARY_MEMORY_ERROR = "session-summary-memory-error"
#: ``close(deadline=...)`` was not a usable non-negative finite number; a
#: safe default was substituted rather than raising or waiting forever.
CODE_SUMMARY_INVALID_DEADLINE = "session-summary-invalid-deadline"
#: Something inside ``close()`` raised that none of the guards above already
#: caught. Should be unreachable; recorded rather than trusted to be.
CODE_CLOSE_ERROR = "session-close-error"
#: ``memory.remember`` returned a ``record_id`` outside the bounded safe
#: shape :data:`_SAFE_RECORD_ID_RE` accepts. Discarded (``None`` used
#: instead) rather than passed through — ``memory`` is duck-typed and
#: untrusted; see the module docstring.
CODE_UNSAFE_RECORD_ID = "session-unsafe-record-id"

_MAX_REASON_LEN = 200

#: Session ids are shown in a report/``repr`` only when they already match
#: this conservative charset — the same one :mod:`embodiment.daemon.state`
#: accepts as a filename stem. Anything else is reported as a hash, never
#: verbatim: an id reaching this module is not assumed to already be safe.
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,200}$")

#: A ``memory.remember`` result's ``record_id`` is accepted only in this
#: bounded, conservative shape (an opaque label needs no more) before it is
#: ever placed on an :class:`AskOutcome` a caller might log or serialize.
#: Anything else is discarded — see :meth:`Session._sanitize_record_id`.
_SAFE_RECORD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

#: The complete set of degradation codes a real
#: :class:`~embodiment.memory.RoomMemory` write can actually return on
#: ``RememberResult.degradation.code`` (``CODE_REMEMBER_DEFERRED`` is handled
#: as its own branch before this set is ever consulted, but is included for
#: completeness). Imported directly from their owning modules rather than
#: hand-copied as literals, so a rename upstream cannot silently widen or
#: narrow this allow-list. Anything else — including a value a hostile or
#: merely buggy duck-typed ``memory`` invents — renders as ``"unknown"``; see
#: :func:`_safe_memory_code`.
_KNOWN_MEMORY_CODES = frozenset(
    {
        CODE_REMEMBER_DEFERRED,
        _MEMORY_CODE_CLOSED,
        _MEMORY_CODE_SATURATED,
        continuity.CODE_INVALID_RECORD,
        continuity.CODE_SUBSYSTEM_ERROR,
    }
)


def _safe_memory_code(code: Any) -> str:
    """*code* if it is a known memory-seam code, else the literal ``"unknown"``.

    *code* comes from a duck-typed, untrusted ``memory`` result (see the
    module docstring's "Privacy" section) — rendering it unchecked into a
    degradation reason let a hostile fake's ``degradation.code`` carry
    arbitrary text straight into a record that promises to carry none.
    """
    if isinstance(code, str) and code in _KNOWN_MEMORY_CODES:
        return code
    return "unknown"


def generate_session_id() -> str:
    """A fresh, daemon-generated session id. Never derived from client input."""
    return secrets.token_hex(16)


def _safe_id_for_report(session_id: str) -> str:
    """*session_id*, verbatim if it is already filename-safe, else a hash."""
    if _SAFE_ID_RE.match(session_id):
        return session_id
    import hashlib

    return (
        "unsafe-"
        + hashlib.sha256(session_id.encode("utf-8", errors="surrogateescape")).hexdigest()[:16]
    )


def _sanitize_deadline(deadline: Any) -> tuple[float, bool]:
    """``(usable_deadline, was_invalid)``. Never raises, never waits forever.

    A caller-supplied deadline is untrusted input: it may be the wrong type,
    ``NaN``, negative, or infinite. Any of those is replaced with
    :data:`DEFAULT_SUMMARY_DEADLINE` (a finite, sane wait) rather than
    propagating a ``ValueError``/``TypeError`` or handing a background wait a
    value that never returns.
    """
    try:
        value = float(deadline)
    except (TypeError, ValueError):
        return DEFAULT_SUMMARY_DEADLINE, True
    if math.isnan(value) or value < 0 or math.isinf(value):
        return DEFAULT_SUMMARY_DEADLINE, True
    return value, False
