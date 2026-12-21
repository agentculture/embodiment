"""embodiment.bus.common — the constants, the degradation vocabulary and the
sanitising helpers of :mod:`embodiment.bus` (split out of it; ``embodiment.bus``
re-exports every name here).

Privacy boundary (read this before wiring a new event source)
---------------------------------------------------------------
``transcript`` and ``reply`` are the ONLY kinds allowed to carry speech — the
user's words and the reply text. Every other kind (``state``, ``mic``,
``turn``, ``degradation``, ``features``, ``clients``, ``heartbeat``) carries
only status, counts, and degradation CODES, never text a person said or a
model produced.

**Round 2, defect 6b: speech is opt-in on a subscription, not opt-out.**
:meth:`Bus.subscribe`'s DEFAULT (``kinds=None``, ``include_speech=False``)
excludes ``transcript``/``reply`` — lesson 7 (private by default) applies to a
subscription's own reach, not just to what is written to disk. A caller that
genuinely wants everything passes ``include_speech=True``; a caller that names
``kinds=`` explicitly (including naming ``transcript``/``reply`` in it) has
already made the deliberate ask, so an explicit ``kinds=`` is honoured as-is
without needing ``include_speech`` too. This module's job is still only to
make the boundary explicit and machine-checkable, not to authenticate WHO may
open a speech-carrying subscription — that enforcement belongs to the SSE
projection layer, task ``t16``.

Degradation vocabulary (C3 — never raise, always record)
------------------------------------------------------------
- :data:`DEGRADED_BROKER_UNAVAILABLE` — events-cli/paho-mqtt not importable,
  the broker refused a connection, or a publish failed.
- :data:`DEGRADED_BROKER_RECOVERED` — round 2, defect 6a: a bounded retry
  (:meth:`Bus.tick`-driven) reached the broker again after it had degraded.
- :data:`DEGRADED_SCHEMA_INVALID` — an event failed its kind's required-field
  contract, or named an unknown ``kind``.
- :data:`DEGRADED_SECRET_REDACTED` — an event's serialised form contained one
  of the literal values passed to ``Bus(redact=...)``.
- :data:`DEGRADED_OVERSIZE` — an event's serialised form exceeded
  :data:`DEFAULT_MAX_EVENT_BYTES` (or the constructor override).
- :data:`DEGRADED_PROTECTED_DROP` — round 2, defect 5: a subscriber's bounded
  queue had to evict a NON-``features`` event (a ``transcript``/``degradation``/
  etc.) as a last resort because no ``features`` event was queued to sacrifice
  instead. The brief said "never" for this; the honest version implemented
  here is "never SILENTLY" — see :data:`_DROP_FIRST_KINDS` and
  :class:`Subscription`.

Every degradation CODE is recorded and counted in bounded memory regardless of
how many times it fires — see "Round 2, defect 4" below.

Reused shapes, not reinvented (lesson 8 — one code path)
------------------------------------------------------------
:func:`fold_degradation` folds any of this package's four existing
degradation shapes — :class:`embodiment.events.EventDegradation`,
:class:`embodiment.turn.TurnDegradation`, :class:`embodiment.continuity.Degradation`
and :class:`embodiment.daemon.state.DegradationRecord` (all four differ in
which attribute carries the human-readable text: ``reason`` on the first
three, ``detail`` on the last) — into the ONE ``{source, code, reason}`` shape
:data:`_REQUIRED_DATA_FIELDS["degradation"]` requires. Every reason string
passed through this module — a folded degradation's, or one built directly for
a ``kind="degradation"`` publish — goes through the SAME sanitiser
(:func:`_sanitize_reason`), which strips Unicode format/bidi characters
(category ``Cf``: RTL/LTR override and embedding marks, zero-width joiners,
etc.).

Round 4 — adopted the shared sanitiser
-----------------------------------------
:mod:`embodiment.safe_reason` landed on ``realtime/phase-b`` (wave-1 lesson
5's package-wide fix — ``turn.py``, ``tools.py`` and ``memory.py`` all broke
the same "no speech in a record" rule the same way, ``str(exc)``, and this
module's own round-2 defect 1 was a fourth instance of exactly that). This
module's private ``_describe_exception`` is now
:func:`~embodiment.safe_reason.describe_exception` at every
exception-to-reason site — it does the same job (class name, ``OSError``
errno NAME, never the message) plus more this module never had: the bounded
``__cause__``/``__context__`` chain, a message-length fact and an 8-hex
fingerprint for correlating repeats without the text, and an operator escape
hatch (``EMBODIMENT_UNSAFE_REASONS=1``) that is off by default and loud about
what turning it on costs. ``tests/test_safe_reason.py``'s AST guard now scans
this module automatically, because it scans every module whose source
mentions ``safe_reason`` — adoption is what binds the guard, not a
maintained list.

``_reason_or_generic`` is UNCHANGED and deliberately not folded into this
adoption: it solves a different problem. ``describe_exception`` sanitises an
EXCEPTION this module caught; ``_reason_or_generic`` sanitises a
``PublishResult.reason`` STRING a broker client handed back with no
exception involved at all — there is no ``BaseException`` for
``describe_exception`` to describe. The two are cousins (both refuse to
trust dependency-supplied text), not the same function.

Round 2, defect 1 (the sanitising helpers below are its fix)
-------------------------------------------------------------
1. **Speech leaked into a degradation reason.** A broker client (or paho
   itself) can raise an exception, or return a ``PublishResult`` whose
   ``.reason``, whose TEXT is attacker/caller-controlled — a broker error
   message can legally echo back the payload it choked on. The round-1 code
   interpolated ``{exc}`` at four sites and copied ``result.reason`` verbatim
   into a degradation ``reason``, which is delivered to every subscriber of
   ``kind="degradation"``, authenticated or not. Fixed at the time with a
   private ``_describe_exception`` returning only the class name and an
   ``OSError`` errno name — since replaced by the shared
   :func:`~embodiment.safe_reason.describe_exception` (round 4, below);
   ``result.reason`` still goes through :func:`_reason_or_generic`, a
   different problem (see round 4's note on why the two are not merged).
   Neither path ever includes ``str(exc)``, ``repr(exc)`` or ``exc.args``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

#: The schema version stamped on every :class:`Event`. Bump this, never the
#: field names, when the envelope shape itself changes.
SCHEMA_VERSION = 1

#: The event kinds this bus knows how to validate and route. A publish
#: naming any other kind is refused and recorded as
#: :data:`DEGRADED_SCHEMA_INVALID` — never silently accepted with an
#: unvalidated shape.
EVENT_KINDS: frozenset[str] = frozenset(
    {
        "state",
        "mic",
        "turn",
        "transcript",
        "reply",
        "degradation",
        "features",
        "clients",
        "heartbeat",
        "conversation",
        "todo",
        "mesh",
        "stream",
        "run",
        "arrival",
        "silence",
    }
)

#: The ONLY kinds allowed to carry speech (the user's words, or Gwen's reply) -- and,
#: since t15, ``mesh``: another agent's words to Gwen and her reply to it.
#: See the module docstring's privacy-boundary section. Excluded from a
#: subscription by default (round 2, defect 6b) — pass
#: ``Bus.subscribe(include_speech=True)`` or an explicit ``kinds=`` to get them.
#: ``stream`` (deviation d5) too: a typed turn's reasoning and answer as they arrive.
#: ``silence`` (issue 90) too: its reason is Gwen's own words about what she heard (it is
#: also in :data:`LOCAL_ONLY_KINDS`: kept off the default subscription, never sent out).
SPEECH_KINDS: frozenset[str] = frozenset({"transcript", "reply", "mesh", "stream", "silence"})

#: Kinds that never leave this process for the broker. Only ``conversation``:
#: conversations are Gwen's own business (deviation d8), so nothing outside the
#: daemon consumes that event. Speech and features DO go to the broker: the
#: operator's word (2026-10-24) is that it is all internal, and what is needed is a
#: way to MARK content as it crosses processes (private/public; human, code or AI
#: input), not to withhold it -- that mark is asked of events-cli and culture-rules.
#: D5 adds ``run`` and ``arrival``: a run's text and an arrival's text must never reach
#: the broker (culture-agents withholds the same content from it on purpose), so both
#: kinds carry ids, states and times only, and stay in this process.
#: ``silence`` (issue 90) too: its ``reason`` is Gwen's own sentence about what she heard,
#: so it stays in this process although it is a speech kind for subscriptions.
LOCAL_ONLY_KINDS: frozenset[str] = frozenset({"conversation", "run", "arrival", "silence"})

#: Fixed heartbeat interval, in seconds. A **judgement call**, not a measured
#: value: 15s is short enough that a dashboard viewer sees the daemon is alive
#: within one refresh cycle of a typical SSE client's own retry/timeout
#: defaults, and long enough that ten attached dashboards cost under one
#: event/second of heartbeat traffic combined. Revisit with a measurement if a
#: real dashboard's staleness tolerance ever needs to be tighter.
HEARTBEAT_INTERVAL_S: float = 15.0

#: Maximum serialised size (UTF-8 bytes) of one event's full envelope JSON
#: form. A **judgement call**: every kind's payload measured in this module's
#: own tests is well under 1 KB, so 8 KiB leaves generous headroom for a
#: longer-than-typical ``transcript``/``reply`` utterance while still bounding
#: what one event can cost a slow consumer or a real-time broker to carry.
DEFAULT_MAX_EVENT_BYTES = 8192

#: Default bound on one subscriber's own queue (number of events, not bytes).
#: A **judgement call**: at the ``features`` publish rate this package's audio
#: pipeline actually produces (~30/s per direction, so up to ~60/s combined),
#: 256 slots is a few seconds of buffering before the drop policy engages —
#: enough to absorb a GC pause or a slow SSE flush without losing a
#: ``transcript``/``degradation`` event under normal load, not so large that a
#: genuinely stuck subscriber can accumulate an unbounded amount of memory.
DEFAULT_SUBSCRIBER_QUEUE_SIZE = 256

#: Default bound on the ONE broker fan-out queue (round 2, defect 2), shared by
#: every publish regardless of how many in-process subscribers exist. A
#: **judgement call**: sized the same order of magnitude as one subscriber's
#: queue — a few seconds of ``features``-rate buffering — because it feeds a
#: single external consumer (the broker) rather than N dashboards, so it does
#: not need N times the headroom.
DEFAULT_BROKER_QUEUE_SIZE = 512

#: How often (seconds) a disabled broker connection is retried, driven by
#: :meth:`Bus.tick`. A **judgement call**: long enough that a broker that is
#: genuinely down for a while is not hammered by reconnect attempts (each of
#: which costs one degradation-ledger increment), short enough that an
#: operator who restarts the broker mid-session sees the daemon recover within
#: a few dashboard refresh cycles.
DEFAULT_BROKER_RETRY_INTERVAL_S: float = 5.0

#: The CloudEvents ``source`` this bus mints when the constructor is not given
#: one explicitly. Mirrors :data:`embodiment.events.DEFAULT_SOURCE`'s shape
#: without importing it, for the same "own degrade path" reason discussed in
#: the module docstring.
DEFAULT_SOURCE = "app://embodiment"

# ── the degradation vocabulary (C3) ─────────────────────────────────────────

#: events-cli/paho-mqtt unavailable, connect failed, or a publish failed.
DEGRADED_BROKER_UNAVAILABLE = "bus-broker-unavailable"
#: A bounded retry (:meth:`Bus.tick`) reached the broker again after it had
#: degraded. Round 2, defect 6a.
DEGRADED_BROKER_RECOVERED = "bus-broker-recovered"
#: An unknown ``kind``, or a known kind missing/mistyping a required field.
DEGRADED_SCHEMA_INVALID = "bus-schema-invalid"
#: The event's serialised form contained a literal value from ``redact=``.
DEGRADED_SECRET_REDACTED = "bus-secret-redacted"  # nosec B105
#: The event's serialised form exceeded the configured maximum size.
DEGRADED_OVERSIZE = "bus-event-oversize"
#: A subscriber's bounded queue evicted a non-``features`` event as a last
#: resort (round 2, defect 5). Never the payload of the evicted event, only
#: its kind — see :meth:`Bus._deliver_and_record_locked`.
DEGRADED_PROTECTED_DROP = "bus-protected-drop"
#: ``publish()`` was called after :meth:`Bus.close`. Round 3, defect 2.
DEGRADED_PUBLISH_AFTER_CLOSE = "bus-publish-after-close"

#: Characters in Unicode category ``Cf`` ("format") — includes every bidi
#: override/embedding/isolate control (U+200E/F, U+202A-E, U+2066-69) and
#: zero-width joiners/non-joiners. Stripped from every degradation ``reason``
#: by :func:`_sanitize_reason`, the ONE sanitiser every reason string in this
#: module goes through (lesson 8).
_STRIP_CATEGORY = "Cf"

#: Restricts a token field (``source``/``code`` on a folded degradation, and —
#: round 2 — a broker's own ``PublishResult.reason``) to a safe, loggable
#: charset — the same discipline this package applies to ids elsewhere
#: (lesson 5: ids are hashed or restricted to this exact charset).
_SAFE_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_MAX_TOKEN_LEN = 80
_MAX_REASON_LEN = 500
#: Kinds dropped FIRST under queue back-pressure — a subscriber's own queue
#: (:class:`Subscription`) AND the shared broker fan-out queue both use this
#: same policy (:func:`_drop_policy`, lesson 8: one code path). Currently just
#: ``features`` — the high-rate kind named in the brief — kept as a set rather
#: than a single constant so a future high-rate kind can join it in one place.
#: ``stream`` (d5) joins it: each event carries the text so far, so a dropped one is
#: superseded by the next and nothing is lost but a frame of the live view.
_DROP_FIRST_KINDS: frozenset[str] = frozenset({"features", "stream"})


def _now_rfc3339() -> str:
    """UTC timestamp, millisecond precision, ``Z`` suffix. Matches events-cli's own form."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _sanitize_reason(text: object) -> str:
    """Strip Unicode format/bidi characters and cap length. The ONE sanitiser (lesson 8)."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) != _STRIP_CATEGORY)
    return cleaned[:_MAX_REASON_LEN]


def _safe_token(value: object) -> str:
    """Restrict a token to a safe charset. Used for ids and codes this module
    itself constructs (where losing a stray character is harmless)."""
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    cleaned = "".join(ch for ch in value if ch in _SAFE_TOKEN_CHARS)
    return cleaned[:_MAX_TOKEN_LEN] or "unknown"


#: The generic fallback :func:`_reason_or_generic` uses when a transport's own
#: text is not already clean. Contains no character outside the safe token
#: charset by construction (checked by ``tests/test_bus.py``), so it can never
#: itself be mistaken for a partially-filtered leak.
_GENERIC_TRANSPORT_REASON = "ok-false"


def _reason_or_generic(value: object) -> str:
    """Surface a transport-controlled reason ONLY when it is already a clean
    safe token; otherwise a fixed generic string. Round 2, defect 1.

    Unlike :func:`_safe_token`, this does NOT strip-then-keep-the-rest — that
    still lets an attacker's own text characters (letters/digits/hyphens/
    underscores/dots) survive verbatim, defeating the point for a marker made
    entirely of "safe" characters. A real broker's ``PublishResult.reason`` is
    always a short slug (e.g. ``"no_conn"``), which passes through unchanged;
    anything that required ANY alteration to become safe is untrusted and is
    replaced wholesale, never partially kept.
    """
    if isinstance(value, str):
        text = value
    else:
        text = "" if value is None else str(value)
    if not text:
        return _GENERIC_TRANSPORT_REASON
    token = _safe_token(text)
    if token != text or token == "unknown":  # nosec B105
        return _GENERIC_TRANSPORT_REASON
    return token


def fold_degradation(record: Any, *, source: str) -> dict[str, str]:
    """Fold any of this package's degradation shapes into ``{source, code, reason}``.

    Handles :class:`embodiment.events.EventDegradation`,
    :class:`embodiment.turn.TurnDegradation`,
    :class:`embodiment.continuity.Degradation` and
    :class:`embodiment.daemon.state.DegradationRecord` — the four shapes named
    in the module docstring — via plain ``getattr``, so this function works on
    any of them (or a duck-typed stand-in in a test) without importing any of
    those modules. ``source`` names WHICH subsystem produced *record* (e.g.
    ``"turn"``, ``"continuity"``, ``"daemon"``, ``"events"``) — it is not read
    off *record* itself, because only one of the four shapes
    (:class:`~embodiment.continuity.Degradation`, whose own ``subsystem``
    field means something narrower — ``"eidetic"``/``"coherence"``) carries
    anything like it, and the other three carry nothing a caller did not
    already know when it caught the exception.

    Never raises: an object missing both ``reason`` and ``detail`` folds to an
    empty reason rather than raising ``AttributeError``.
    """
    code = getattr(record, "code", None)
    reason = getattr(record, "reason", None)
    if reason is None:
        reason = getattr(record, "detail", None)
    return {
        "source": _safe_token(source),
        "code": _safe_token(code),
        "reason": _sanitize_reason(reason),
    }


@dataclass(frozen=True)
class BusDegradation:
    """One recorded, host-visible transition on a :class:`Bus` (constraint C3)."""

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class BusCloseReport:
    """What :meth:`Bus.close` actually did. Never raises; always returned."""

    closed_broker_client: bool
    subscribers_closed: int
    elapsed_s: float
    broker_worker_stopped: bool
    broker_events_unsent: int
