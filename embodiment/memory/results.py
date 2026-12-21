"""The result records of :mod:`embodiment.memory`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from embodiment.continuity import Degradation

# ---------------------------------------------------------------------------
# outcomes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RememberResult:
    """Result of one :meth:`RoomMemory.remember`.

    ``visibility`` is carried explicitly so a host can *see* what was written
    rather than infer it from a default it did not pass — which is the whole
    failure mode this layer exists to prevent.
    """

    ok: bool
    record_id: Optional[str]
    visibility: str
    degradation: Optional[Degradation] = None
    raw: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ok": self.ok,
            "record_id": self.record_id,
            "visibility": self.visibility,
        }
        if self.degradation is not None:
            data["degradation"] = self.degradation.to_dict()
        return data


@dataclass(frozen=True)
class ForgetResult:
    """Result of one :meth:`RoomMemory.forget`.

    ``code`` is the degradation's code when ``ok`` is false — the one field a
    caller branches on (an unknown id, an already archived record, a deferred
    write, a closed layer) — and ``None`` on success. The id is echoed; the
    record's text never is.
    """

    ok: bool
    record_id: Optional[str]
    visibility: str
    code: Optional[str] = None
    degradation: Optional[Degradation] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ok": self.ok,
            "record_id": self.record_id,
            "visibility": self.visibility,
            "code": self.code,
        }
        if self.degradation is not None:
            data["degradation"] = self.degradation.to_dict()
        return data


@dataclass(frozen=True)
class RecallResult:
    """Result of one :meth:`RoomMemory.recall`.

    ``mode`` is :data:`RECALL_MODE_LEXICAL`, :data:`RECALL_MODE_SEMANTIC`, or
    ``None`` when the call never completed — a recall that missed its deadline
    used no mode, and naming one would be an invention.

    ``degradations`` is a tuple because one recall can degrade twice: an
    embedder that is down (:data:`CODE_EMBEDDER_OFFLINE`) and a reinforcement
    write-back that then fails (``continuity.CODE_REINFORCE_FAILED``) are
    separate facts a host may want to see separately.
    """

    ok: bool
    records: list[dict[str, Any]]
    mode: Optional[str]
    degradations: tuple[Degradation, ...] = field(default_factory=tuple)
    #: The best cosine similarity among the candidates a SEMANTIC recall scored
    #: — whether or not it cleared the threshold — so a host can decide how
    #: relevant the answer was (t13's follow-up rule). ``None`` for any recall
    #: that did not run semantic, or that scored no candidate.
    relevance: Optional[float] = None
    #: The similarity threshold that semantic recall applied; ``None`` otherwise.
    threshold: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "records": list(self.records),
            "mode": self.mode,
            "degradations": [d.to_dict() for d in self.degradations],
            "relevance": self.relevance,
            "threshold": self.threshold,
        }


@dataclass(frozen=True)
class IngestResult:
    """Result of one :meth:`RoomMemory.ingest_records`. Ids only, never text.

    ``ok`` means every record is accounted for: written, or collapsed (reported,
    and either kept out or replacing a record it superseded). Anything in
    ``failed`` or ``not_attempted`` means the batch is NOT done and a caller
    should leave it queued: every write is an idempotent upsert by id, so a
    retry converges.
    """

    ok: bool
    written: tuple[str, ...] = ()
    #: ``(record_id, existing_id)``: a record whose text hash matched an existing
    #: record. Not written, unless the existing record is the one it supersedes.
    collapsed: tuple[tuple[str, str], ...] = ()
    #: Ids whose lifecycle was flipped because a written record superseded them.
    superseded: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()  # (record_id, code)
    not_attempted: tuple[str, ...] = ()
    degradations: tuple[Degradation, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "written": list(self.written),
            "collapsed": [list(pair) for pair in self.collapsed],
            "superseded": list(self.superseded),
            "failed": [list(pair) for pair in self.failed],
            "not_attempted": list(self.not_attempted),
            "degradations": [d.to_dict() for d in self.degradations],
        }


@dataclass(frozen=True)
class IngestForgetResult:
    """Result of :meth:`RoomMemory.forget_source` or :meth:`RoomMemory.forget_ids`.

    ``matched`` counts the records the enumeration selected (``forget_ids``: the
    ids asked for). ``archived`` were flipped now; ``already_archived`` and
    ``not_found`` are facts about the store, not errors; ``failed`` is
    ``(record_id, code)``. ``ok`` is true when nothing failed.
    """

    ok: bool
    source: Optional[str] = None
    source_id: Optional[str] = None
    matched: int = 0
    archived: tuple[str, ...] = ()
    already_archived: tuple[str, ...] = ()
    not_found: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()
    degradations: tuple[Degradation, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "source": self.source,
            "source_id": self.source_id,
            "matched": self.matched,
            "archived": list(self.archived),
            "already_archived": list(self.already_archived),
            "not_found": list(self.not_found),
            "failed": [list(pair) for pair in self.failed],
            "degradations": [d.to_dict() for d in self.degradations],
        }


@dataclass(frozen=True)
class AbandonedDrain:
    """The abandoned-worker ledger, plus what the bound cost to enforce.

    ``dropped`` counts entries evicted since the previous drain. It is here,
    rather than on a separate property a host has to remember to read, because
    the whole point is that one read tells a host both what it got and what it
    missed.
    """

    records: tuple[Degradation, ...] = ()
    dropped: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "records": [degradation.to_dict() for degradation in self.records],
            "dropped": self.dropped,
        }


@dataclass(frozen=True)
class CloseReport:
    """What :meth:`RoomMemory.close` left behind, named rather than counted.

    A shutdown that returns "there was 1 thing pending" gives a host nothing to
    act on. This names the record ids, because the host's next move — wait
    longer, or hard-exit and write the ids into its own crash ledger — is only
    available to someone holding them.

    **Ids only, never text.** Every id here is a content hash of a line spoken
    in a room; the line itself never leaves the store through this object, its
    ``repr``, or a degradation reason.

    Fields
    ------
    landed:
        Writes that completed successfully during the wait.
    unconfirmed:
        Writes still in flight when the deadline passed. These **may or may not**
        land: the worker was not killed, so on a normal interpreter exit it
        still will (see :meth:`RoomMemory.close`), and on a hard exit it will
        not. Each one has a :data:`CODE_REMEMBER_UNCONFIRMED_AT_CLOSE`
        degradation in :attr:`degradations`.
    failed:
        Writes that resolved *badly* during the wait. Kept separate from
        ``unconfirmed`` because the two say different things: this one is
        settled and definitely did not land, and collapsing it into either of
        the other buckets would misreport it. Already on the abandoned ledger.
    reads_abandoned:
        How many recalls were still running. They are dropped without waiting —
        a read loses nothing.
    abandoned_dropped:
        Ledger entries evicted by the bound since the last drain. Carried here
        so a host that only looks at the shutdown report still learns that some
        failure detail was lost.
    """

    landed: tuple[str, ...] = ()
    unconfirmed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    reads_abandoned: int = 0
    abandoned_dropped: int = 0
    degradations: tuple[Degradation, ...] = ()

    @property
    def ok(self) -> bool:
        """``True`` when nothing was left in doubt and nothing failed.

        Abandoned *reads* do not make a close unclean: dropping a read costs
        the host nothing it had not already given up on.
        """
        return not self.unconfirmed and not self.failed

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "landed": list(self.landed),
            "unconfirmed": list(self.unconfirmed),
            "failed": list(self.failed),
            "reads_abandoned": self.reads_abandoned,
            "abandoned_dropped": self.abandoned_dropped,
            "degradations": [d.to_dict() for d in self.degradations],
        }
