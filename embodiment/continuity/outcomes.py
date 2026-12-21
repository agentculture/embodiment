"""The outcome records of :mod:`embodiment.continuity`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from embodiment.continuity.common import FULL_CONTINUITY, NO_CONTINUITY, PARTIAL_CONTINUITY


@dataclass(frozen=True)
class Degradation:
    """One recorded, host-visible continuity degradation (constraint C3).

    Never inferred implicitly — every non-nominal path through this module
    constructs one of these and returns it on the outcome, rather than raising
    or silently returning an empty value that looks like success.

    Fields
    ------
    subsystem:
        ``"eidetic"`` or ``"coherence"``.
    stage:
        Which call degraded: ``"remember"``, ``"recall"``, ``"assess"`` or
        ``"probe"``.
    code:
        A stable machine token from the ``CODE_*`` vocabulary above — a caller
        branches on this, never on ``reason``'s free text.
    reason:
        Short human-readable cause, capped to :data:`_MAX_REASON_LEN` chars.
    exception:
        The exception class name, when one was caught (``None`` for a
        degradation that never reached the subsystem, e.g. an import failure or
        a missing storage anchor). This replaces the subprocess adapter's
        ``exit_code``, which has no in-process meaning.
    """

    subsystem: str
    stage: str
    code: str
    reason: str
    exception: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "subsystem": self.subsystem,
            "stage": self.stage,
            "code": self.code,
            "reason": self.reason,
        }
        if self.exception is not None:
            data["exception"] = self.exception
        return data


@dataclass(frozen=True)
class RememberOutcome:
    """Result of one :func:`remember` call.

    ``raw`` carries the record as actually upserted (eidetic's own
    ``Record.to_dict()``), so a host can see exactly what was stored — including
    the fields this seam defaulted.
    """

    ok: bool
    record_id: Optional[str]
    degradation: Optional[Degradation]
    raw: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"ok": self.ok, "record_id": self.record_id}
        if self.degradation is not None:
            data["degradation"] = self.degradation.to_dict()
        return data


@dataclass(frozen=True)
class ArchiveOutcome:
    """Result of one :func:`archive` call.

    ``record_id`` is the id that was asked for, echoed so a caller holding
    several outcomes can tell them apart. It carries no text: an archived
    record's content stays where it was, on disk, and never rides out through
    this object.
    """

    ok: bool
    record_id: Optional[str]
    degradation: Optional[Degradation]

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"ok": self.ok, "record_id": self.record_id}
        if self.degradation is not None:
            data["degradation"] = self.degradation.to_dict()
        return data


@dataclass(frozen=True)
class RecallOutcome:
    """Result of one :func:`recall` call.

    ``records`` are eidetic's own ``Record.to_dict()`` dicts — byte-identical
    to what ``eidetic recall --json`` emitted, so consumers written against the
    subprocess adapter keep working. Ranking, relevance and freshness stay
    entirely inside eidetic; this module reads no score and computes none.

    ``ok`` can be ``True`` alongside a ``degradation``: a recall whose passive
    reinforcement write-back failed still returns its records
    (:data:`CODE_REINFORCE_FAILED`).
    """

    ok: bool
    records: list[dict[str, Any]]
    degradation: Optional[Degradation]

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"ok": self.ok, "records": list(self.records)}
        if self.degradation is not None:
            data["degradation"] = self.degradation.to_dict()
        return data


@dataclass(frozen=True)
class AssessOutcome:
    """Result of one :func:`assess` call.

    ``ok`` is ``True`` whenever a usable report was produced — **including a
    partial one**. A partial report (some domain listed in ``unavailable``) is
    still ``ok`` per coherence's own "partial availability is success"
    contract; the trap this type exists to close is that ``ok`` alone must
    NEVER be read as "nothing degraded" — check ``degradation`` for that.
    """

    ok: bool
    domains: dict[str, Any]
    unavailable: dict[str, Any]
    degradation: Optional[Degradation]
    raw: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ok": self.ok,
            "domains": dict(self.domains),
            "unavailable": dict(self.unavailable),
        }
        if self.degradation is not None:
            data["degradation"] = self.degradation.to_dict()
        return data


@dataclass(frozen=True)
class ContinuityStatus:
    """A cheap availability read across both subsystems — no real work done.

    ``mode`` is the mechanical classification of the two booleans below; it is
    NOT a policy decision about what to do in each mode — that is t14's
    lifecycle-checkpoint job, one layer up.
    """

    eidetic_available: bool
    coherence_available: bool
    degradations: tuple[Degradation, ...]

    @property
    def mode(self) -> str:
        if self.eidetic_available and self.coherence_available:
            return FULL_CONTINUITY
        if self.eidetic_available or self.coherence_available:
            return PARTIAL_CONTINUITY
        return NO_CONTINUITY

    def to_dict(self) -> dict[str, Any]:
        return {
            "eidetic_available": self.eidetic_available,
            "coherence_available": self.coherence_available,
            "mode": self.mode,
            "degradations": [d.to_dict() for d in self.degradations],
        }
