"""The batch tallies and settings records of :mod:`embodiment.memory`."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory.codes import CODE_CLOSED, CODE_INGEST_COLLAPSED, CODE_INGEST_NOT_ATTEMPTED
from embodiment.memory.common import DEFAULT_SIMILARITY_THRESHOLD, EmbedProbe
from embodiment.memory.helpers import _degradation, _shown_id
from embodiment.memory.results import IngestForgetResult, IngestResult
from embodiment.safe_reason import safe_label
from embodiment.vectors import VectorCache


@dataclass
class _IngestTally:
    """The running outcome of one :meth:`RoomMemory.ingest_records` batch."""

    written: list[str] = field(default_factory=list)
    collapsed: list[tuple[str, str]] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    degradations: list[Degradation] = field(default_factory=list)

    def invalid(self, raw: Any, reason: str) -> None:
        self.failed.append((_shown_id(raw), continuity.CODE_INVALID_RECORD))
        self.degradations.append(_degradation("ingest", continuity.CODE_INVALID_RECORD, reason))

    def job_failed(self, identifier: str, value: Any, degradation: Optional[Degradation]) -> None:
        self.failed.append((identifier, str(value)))
        if degradation is not None:
            self.degradations.append(degradation)

    def collapse(self, identifier: str, detail: str, *, replaced: bool) -> None:
        self.collapsed.append((identifier, detail))
        tail = (
            f"{safe_label(detail)}, which it supersedes; it replaced it"
            if replaced
            else f"{safe_label(detail)}; it was not written"
        )
        self.degradations.append(
            _degradation(
                "ingest",
                CODE_INGEST_COLLAPSED,
                f"record {safe_label(identifier)} has the same text as {tail}",
            )
        )

    def outcome(self, identifier: str, value: Any) -> None:
        """Fold one worker answer ``(kind, detail, flipped)`` (see ``_ingest_one``)."""
        kind, detail, flipped = value
        if kind == "written":
            self.written.append(identifier)
        elif kind == "collapsed":
            self.collapse(identifier, str(detail), replaced=False)
        elif kind == "replaced":
            self.written.append(identifier)
            self.collapse(identifier, str(detail), replaced=True)
            self.superseded.append(str(detail))
        else:  # "failed": the seam refused the write or the supersede flip
            self.job_failed(identifier, detail.code if detail else CODE_CLOSED, detail)
            return
        if flipped:
            self.superseded.append(flipped)

    def result(self, not_attempted: tuple[str, ...]) -> IngestResult:
        if not_attempted:
            self.degradations.append(
                _degradation(
                    "ingest",
                    CODE_INGEST_NOT_ATTEMPTED,
                    f"the batch stopped early; {len(not_attempted)} record(s) were not written",
                )
            )
        return IngestResult(
            ok=not self.failed and not not_attempted,
            written=tuple(self.written),
            collapsed=tuple(self.collapsed),
            superseded=tuple(self.superseded),
            failed=tuple(self.failed),
            not_attempted=not_attempted,
            degradations=tuple(self.degradations),
        )


@dataclass
class _ArchiveTally:
    """The running outcome of one :meth:`RoomMemory._archive_ids` pass."""

    archived: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    degradations: list[Degradation] = field(default_factory=list)

    def fail(self, identifiers: Iterable[str], code: str) -> None:
        self.failed.extend((identifier, code) for identifier in identifiers)

    def seam_answer(self, identifier: str, seam: Optional[Degradation]) -> None:
        """Sort a refused archive: a fact about the store, or a failure."""
        code = getattr(seam, "code", None)
        if code == continuity.CODE_ALREADY_ARCHIVED:
            self.already.append(identifier)
        elif code == continuity.CODE_RECORD_NOT_FOUND:
            self.missing.append(identifier)
        else:
            self.fail([identifier], str(code or CODE_CLOSED))
            if seam is not None:
                self.degradations.append(seam)

    def out_of_time(self, identifiers: Sequence[str]) -> None:
        """The one deadline ran out: the rest were not attempted (a retry resumes)."""
        self.fail(identifiers, CODE_INGEST_NOT_ATTEMPTED)
        self.degradations.append(
            _degradation(
                "forget",
                CODE_INGEST_NOT_ATTEMPTED,
                f"the forget deadline ran out; {len(identifiers)} record(s) were not "
                "archived and a retry continues from them",
            )
        )

    def result(self) -> IngestForgetResult:
        return IngestForgetResult(
            ok=not self.failed,
            archived=tuple(self.archived),
            already_archived=tuple(self.already),
            not_found=tuple(self.missing),
            failed=tuple(self.failed),
            degradations=tuple(self.degradations),
        )


@dataclass(frozen=True)
class MemorySeams:
    """The injection seams of a :class:`RoomMemory`; ``None`` keeps the default.

    *remember_fn*, *recall_fn*, *archive_fn* and *list_fn* stand in for the
    continuity calls, *reinforce_fn* for the recall-count bump, *clock* for the
    monotonic clock and *spawn* for the daemon-thread launcher. Tests inject
    them so a deadline can block on command instead of really sleeping.
    """

    remember_fn: Optional[Callable[..., Any]] = None
    recall_fn: Optional[Callable[..., Any]] = None
    archive_fn: Optional[Callable[..., Any]] = None
    list_fn: Optional[Callable[..., Any]] = None
    reinforce_fn: Optional[Callable[..., Any]] = None
    clock: Optional[Callable[[], float]] = None
    spawn: Optional[Callable[[Callable[[], None]], None]] = None


@dataclass(frozen=True)
class SemanticRecall:
    """The semantic-recall settings of a :class:`RoomMemory`.

    *embedder* is an ``embodiment.vectors.EmbedderClient`` (or a fake with
    ``embed``/``state``/``maybe_reprobe`` and ``model``); *vector_cache* must be
    :func:`vector_cache_for` of it. No embedder (the default) means no semantic
    recall. *embed_probe* overrides :func:`default_embed_probe`.
    """

    embedder: Optional[Any] = None
    vector_cache: Optional[VectorCache] = None
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD
    embed_probe: Optional[EmbedProbe] = None
