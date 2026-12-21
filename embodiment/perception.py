"""Perception intake — the front door that builds a :class:`ContextPacket`
from an operator's request (task t8).

Colleague's ``senses.py`` (1139 lines, read-only reference for this task) names
the invariant this module exists to hold: ``ContextPacket.original`` is set from
the caller's input **verbatim, never from model output** — the core invariant of
the whole perception arc. A presence layer that can lose or mutate the user's
actual words is worse than no presence layer at all.

Structural enforcement, not convention
---------------------------------------
:func:`perceive` builds every returned :class:`~embodiment.contract.ContextPacket`
from exactly ONE call, ``ContextPacket(original=text, **fields)``, where ``text``
is the caller's argument (coerced to ``str``, never stripped/trimmed/normalized)
and ``fields`` comes from :func:`_extract_fields` — a fixed allowlist of the
FIVE non-``original`` :class:`ContextPacket` fields
(``interpretation``/``confidence``/``task_type``/``omissions``/``ack``).
:func:`_extract_fields` never reads a ``"original"`` key out of the model's
parsed JSON, so a hostile completion that emits one has *no path* into the
packet — there is no code to delete to introduce the bug, only code to
deliberately add. This is also why :func:`perceive` never routes model output
through :meth:`ContextPacket.from_dict`: that classmethod *does* read
``data.get("original", "")`` (it exists to round-trip a whole packet read back
from an artifact, where that is correct), so handing it raw model JSON would be
exactly the mistake this module exists to make impossible.

Fenced payloads (embodiment#15)
-------------------------------
The first live contact with a real senses model (Gemma 4 12B) found the seam
could not read a perfectly good answer: instruct models routinely wrap JSON in a
markdown code fence, and ``json.loads`` does not. :func:`_unfence` normalises
that shape — a leading ```` ```json ```` / ```` ``` ```` and its closing fence,
tolerant of a language tag, surrounding prose or whitespace, and a missing
closing fence.

Two properties keep it safe. It is a **fallback**: :func:`_parse_json_object`
parses the raw payload first and only reaches for the fence when that fails, so
every payload that parses today parses identically tomorrow (including one whose
*string values* contain a fence marker). And it is applied to **model output
only** — never to ``text`` — so it is structurally incapable of touching the
verbatim invariant. ``tests/test_perception.py`` asserts both over this module's
own AST.

Never-raise
-----------
:func:`perceive` is the ONE public entry point here and it never raises. The
four fault classes named in the build brief (C3) — a dead port, a request
error, a context/window overflow, and lossy/malformed JSON — are all just
``Exception`` subclasses raised either by the caller's injected ``interpret``
seam (a dead port, a request error, an overflow reported by the completion
layer) or by this module's own parsing (:func:`json.loads` on lossy JSON,
or an :class:`_IntakeFault` on empty/non-object content). They all degrade the
same way: the caller's verbatim text still becomes a returned packet's
``original`` (nothing is lost), and a degraded
:class:`~embodiment.contract.SensesRecord` is returned alongside it so the
fallback is never silent (C3). With no ``interpret`` seam configured at all,
``perceive`` still returns a packet (no model call is not a fault — it is the
museless-style default path, mirroring :mod:`embodiment.presence_engine`'s
"museless is the primary path" stance).

An outer guard wraps the whole intake so the promise holds even for the
unforeseen — a hostile response object whose token attributes explode, or a
host's own ``on_degrade`` sink raising. Both degrade; neither escapes. The ONE
thing deliberately outside that guard is the caller's own ``str(original)``
coercion: a value that cannot be rendered has no verbatim text to preserve, and
inventing one (``""``) would break the very invariant this module holds.

Degradation is never silent (C3)
--------------------------------
The second, more serious half of embodiment#15 was a run that returned empty
model-derived fields and reported ``degraded=False`` — the seam returned nothing
and called itself healthy. So a parsed payload that carries **no
interpretation** is a degradation, not a clean intake: interpretation is the
load-bearing field, and a packet without one carries no reading of the request
at all. It degrades to the same shape every other fault does.

Each degradation names itself with one of four codes
(:data:`DEGRADED_SEAM_FAULT`, :data:`DEGRADED_CONTENT_ABSENT`,
:data:`DEGRADED_PAYLOAD_UNREADABLE`, :data:`DEGRADED_INTERPRETATION_EMPTY`),
handed to the optional ``on_degrade`` sink as a :class:`PerceptionDegradation`
— the same ``code``/``reason`` shape :mod:`embodiment.loop`,
:mod:`embodiment.muse` and :mod:`embodiment.events` record, so one host reader
folds them all. The sink is opt-in; ``SensesRecord.degraded`` remains the
always-on signal, and it is now truthful.

Stdlib only (constraint C1): ``json``, ``dataclasses`` plus
:mod:`embodiment.contract`.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.contract import ContextPacket, ModelResponse, SensesRecord

__all__ = [
    "INTAKE_POINT",
    "DEGRADED_SEAM_FAULT",
    "DEGRADED_CONTENT_ABSENT",
    "DEGRADED_PAYLOAD_UNREADABLE",
    "DEGRADED_INTERPRETATION_EMPTY",
    "PerceptionDegradation",
    "perceive",
]

from embodiment.perception_common import (  # noqa: F401
    _MAX_ACK_LEN,
    _MAX_REASON_LEN,
    DEGRADED_CONTENT_ABSENT,
    DEGRADED_INTERPRETATION_EMPTY,
    DEGRADED_PAYLOAD_UNREADABLE,
    DEGRADED_SEAM_FAULT,
    INTAKE_POINT,
    PerceptionDegradation,
    _IntakeFault,
)
from embodiment.perception_parse import (  # noqa: F401
    _coerce_ack,
    _coerce_omissions,
    _extract_content,
    _extract_fields,
    _parse_json_object,
    _require_interpretation,
    _token_total,
    _unfence,
)


def perceive(
    original: Any,
    *,
    interpret: Optional[Callable[[str], ModelResponse | str]] = None,
    point: str = INTAKE_POINT,
    clock: Optional[Callable[[], float]] = None,
    on_degrade: Optional[Callable[[PerceptionDegradation], None]] = None,
) -> tuple[ContextPacket, SensesRecord]:
    """Perceive *original* into a :class:`ContextPacket`. Never raises.

    Parameters
    ----------
    original:
        The operator's verbatim request. Coerced to ``str`` when not already
        one (a defensive, identity-preserving coercion — ``str()`` on a
        ``str`` returns the same value) and then NEVER touched again: no
        ``.strip()``, no truncation, no normalization. This is the only value
        that ever reaches the returned packet's ``original`` field.
    interpret:
        The injected model seam — the ONE thing in this module that may talk
        to a network. Called as ``interpret(text)`` with the same verbatim
        text, expected to return either an
        :class:`~embodiment.contract.ModelResponse` (its ``.content`` is read)
        or a plain ``str`` of the raw completion text. ``None`` (the default)
        means no perception seam is configured — a clean, non-degraded packet
        is still returned, carrying only ``original``.
    point:
        The invocation-point label recorded on the returned
        :class:`~embodiment.contract.SensesRecord` (default
        :data:`INTAKE_POINT`).
    clock:
        Optional wall-clock callable for measuring ``latency``. ``None`` (the
        default, and the common case — this module has no opinion about
        timekeeping) leaves ``latency`` at ``None`` rather than fabricating a
        measurement. A ``clock`` that itself raises is treated as "no
        timestamp available", never as an intake failure.
    on_degrade:
        Optional sink, called once per degradation with the
        :class:`PerceptionDegradation` naming which fault class fired. Opt-in
        detail only: ``SensesRecord.degraded`` reports the transition whether or
        not a sink is wired. A sink that raises degrades the intake it was being
        told about (the record still says ``degraded``) and never escapes.

    Returns
    -------
    (ContextPacket, SensesRecord)
        Always a REAL packet (never ``None``) whose ``original`` is *text*,
        verbatim. On a clean intake the packet also carries the model's
        interpretation/confidence/task_type/omissions/ack and the record has
        ``degraded=False`` with the completion's summed token count. On ANY
        failure — no ``interpret`` result, a raised fault of any kind,
        unparsable/lossy JSON, or a payload carrying no interpretation — the
        packet still carries ``original`` and the record has ``degraded=True``,
        ``tokens=None``.
    """
    text = original if isinstance(original, str) else str(original)
    try:
        return _intake(text, interpret=interpret, point=point, clock=clock, on_degrade=on_degrade)
    except Exception:  # noqa: BLE001  # never-raise is this module's headline promise
        # The last guard, and deliberately not reachable by any named fault
        # class: those are handled inside _intake, with a code. What lands here
        # is the unforeseen — a hostile response object, or the host's own
        # on_degrade sink raising (which is why this path does not try to notify
        # it again). The host still gets its verbatim words and a degraded
        # record, which is the whole contract.
        return ContextPacket(original=text), SensesRecord(point=point, degraded=True)


def _intake(
    text: str,
    *,
    interpret: Optional[Callable[[str], ModelResponse | str]],
    point: str,
    clock: Optional[Callable[[], float]],
    on_degrade: Optional[Callable[[PerceptionDegradation], None]],
) -> tuple[ContextPacket, SensesRecord]:
    """The intake proper, under :func:`perceive`'s never-raise guard."""
    if interpret is None:
        # No perception seam configured: not a fault, the default path — zero
        # model calls, a clean (non-degraded) record, same shape as
        # presence_engine's "museless" lane.
        return ContextPacket(original=text), SensesRecord(point=point, degraded=False)

    start = _now(clock)
    try:
        response = interpret(text)
        raw = _extract_content(response)
        data = _parse_json_object(raw)
        fields = _extract_fields(data)
        _require_interpretation(fields)
    except _IntakeFault as fault:
        return _degraded(text, point, _since(clock, start), fault.code, fault.reason, on_degrade)
    except Exception as exc:  # noqa: BLE001  # every seam fault degrades identically (C3)
        return _degraded(
            text,
            point,
            _since(clock, start),
            DEGRADED_SEAM_FAULT,
            f"{type(exc).__name__}: {exc}",
            on_degrade,
        )

    packet = ContextPacket(original=text, **fields)
    return packet, SensesRecord(
        point=point,
        latency=_since(clock, start),
        tokens=_token_total(response),
        degraded=False,
    )


def _degraded(
    text: str,
    point: str,
    latency: Optional[float],
    code: str,
    reason: str,
    on_degrade: Optional[Callable[[PerceptionDegradation], None]],
) -> tuple[ContextPacket, SensesRecord]:
    """The ONE degraded return: verbatim packet, degraded record, named cause.

    The result is built *before* the sink is called, so a sink that raises
    cannot decide what the host gets: :func:`perceive`'s outer guard returns the
    same degraded shape, losing only the latency measurement.
    """
    result = (
        ContextPacket(original=text),
        SensesRecord(point=point, latency=latency, tokens=None, degraded=True),
    )
    if on_degrade is not None:
        on_degrade(PerceptionDegradation(code=code, reason=reason[:_MAX_REASON_LEN]))
    return result


def _now(clock: Optional[Callable[[], float]]) -> Optional[float]:
    """Read *clock*, or ``None`` when absent or itself failing.

    A broken clock is not one of the four named fault classes and must not be
    mistaken for one: it degrades the TIMESTAMP only, never the intake.
    """
    if clock is None:
        return None
    try:
        return clock()
    except Exception:  # noqa: BLE001  # a clock failure is not an intake failure
        return None


def _since(clock: Optional[Callable[[], float]], start: Optional[float]) -> Optional[float]:
    """Elapsed time since *start*, or ``None`` when unmeasurable."""
    if start is None:
        return None
    now = _now(clock)
    if now is None:
        return None
    return now - start
