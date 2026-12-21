"""Context shapes: sub-results, context packets, senses records (moved from `contract`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from embodiment.contract_base import (
    _as_sequence,
    _coerce_ack,
    _coerce_float,
    _coerce_int,
    _coerce_omissions,
)
from embodiment.contract_model import Usage


@dataclass
class SubResult:
    """The result of one delegated sub-task driven by a nested child work item.

    A work item may delegate a scoped sub-task to a nested child work item; each
    child produces a ``SubResult`` recorded on the parent
    ``TaskResult.sub_results``.

    Cost attribution is **nested-only**: the child carries its OWN ``usage`` and
    the parent ``TaskResult.usage`` is NOT summed with its children's — a reader
    sums them explicitly if a roll-up is wanted.
    """

    task_id: str
    engine: str
    model: str
    status: str
    summary: str = ""
    changed_files: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    role: Optional[str] = None
    """The typed-subagent role this child ran as, or ``None`` for the default
    full-surface delegation. Omitted from ``to_dict`` when None so a role-less
    child serializes byte-identically to the pre-role contract."""
    parent: Optional[str] = None
    """The parent work item's ``task_id`` (lineage), or ``None`` when the child
    was not recorded with a parent link. Lets a subagent tree be walked from
    artifacts alone — child artifacts name their parent, so a tree of delegated
    work items is reconstructable without external bookkeeping. Populated
    structurally by the caller that mints the child, never inferred. Omitted
    from ``to_dict`` when ``None``."""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "task_id": self.task_id,
            "engine": self.engine,
            "model": self.model,
            "status": self.status,
            "summary": self.summary,
            "changed_files": list(self.changed_files),
            "usage": self.usage.to_dict(),
        }
        # Omit-when-None: a role-less child is byte-identical to the pre-role shape.
        if self.role is not None:
            d["role"] = self.role
        # Same omit-when-None treatment for lineage.
        if self.parent is not None:
            d["parent"] = self.parent
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubResult":
        return cls(
            task_id=str(data["task_id"]),
            engine=str(data["engine"]),
            model=str(data["model"]),
            status=str(data["status"]),
            summary=str(data.get("summary", "")),
            changed_files=list(data.get("changed_files", [])),
            usage=Usage.from_dict(data.get("usage", {})),
            role=data.get("role"),
            parent=data.get("parent"),
        )


@dataclass
class ContextPacket:
    """The perception seam's interpretation of an operator's request.

    The "senses" seam is a tools-off front door that reads the operator's
    *verbatim* request and produces a structured interpretation before the
    "cortex" seam drives the loop. The packet rides the contract as the optional
    ``Task.context_packet`` and is echoed back (serialized) inside the
    :class:`SensesBlock` on ``TaskResult.senses``.

    Fields
    ------
    original:
        The operator's verbatim original text. This must round-trip through
        JSON **byte-for-byte** — no normalization, no trimming — because it is
        the audit-trail record of exactly what was asked, and it is set from the
        caller's input, never from model output. (Only ``interpretation`` is a
        derived/normalized reading; ``original`` is sacrosanct.)
    interpretation:
        What the perception seam believes the request means — a normalized,
        possibly reworded reading of ``original``.
    confidence:
        The seam's confidence in ``interpretation`` (typically 0.0-1.0).
    task_type:
        A short classification of the request (e.g. ``"bugfix"``, ``"feature"``,
        ``"docs"``).
    omissions:
        What the seam judged the request left implicit or omitted — one short
        string per gap (e.g. ``"which file"``, ``"acceptance criteria"``).
    ack:
        The acknowledgment line for this request — produced in the SAME intake
        completion as the rest of the packet (zero extra calls, zero extra
        latency), rendered before the loop's first step. ``None`` when no ack was
        produced (a degraded intake, or a run that predates this field) —
        omitted from ``to_dict`` so a packet without an acknowledgment
        serializes byte-identically to before this field existed.
    """

    original: str
    interpretation: str = ""
    confidence: float = 0.0
    task_type: str = ""
    omissions: list[str] = field(default_factory=list)
    ack: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "original": self.original,
            "interpretation": self.interpretation,
            "confidence": self.confidence,
            "task_type": self.task_type,
            "omissions": list(self.omissions),
        }
        # ack gets the same omit-when-None treatment as the rest of the
        # contract's optional fields.
        if self.ack is not None:
            data["ack"] = self.ack
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ContextPacket":
        """Coerce a raw ``ContextPacket``-shaped mapping read back from an artifact.

        ``original`` is kept **verbatim**: ``str()`` on an already-string value
        is identity, so the operator's exact text (whitespace, newlines,
        unicode) survives byte-for-byte. ``confidence`` is a best-effort numeric
        coercion — a value that cannot be parsed as ``float`` falls back to
        ``0.0`` rather than raising. ``ack`` is defensively coerced via
        :func:`_coerce_ack`: a non-string value (absent, explicit ``null``, a
        number, or a dict from a malformed artifact) degrades to ``None``; a
        string is stripped of surrounding whitespace (an empty/whitespace-only
        result also degrading to ``None``) and hard-capped to
        :data:`_MAX_ACK_LEN` characters.
        """
        return cls(
            original=str(data.get("original", "")),
            interpretation=str(data.get("interpretation", "")),
            confidence=_coerce_float(data.get("confidence"), 0.0) or 0.0,
            task_type=str(data.get("task_type", "")),
            omissions=_coerce_omissions(data.get("omissions")),
            ack=_coerce_ack(data.get("ack")),
        )


@dataclass
class SensesRecord:
    """One perception-seam invocation record.

    A single per-invocation fact collected inside the :class:`SensesBlock` on
    ``TaskResult.senses`` — the unit a degradation ledger is built from: every
    invocation that fell back records one, so an app that *appears* attentive
    and is not is diagnosable from the artifact alone.

    Fields
    ------
    point:
        Which invocation point fired (a free-form label, e.g. ``"interpret"``).
    latency:
        Wall-clock seconds the call took, or ``None`` when not measured.
    tokens:
        Total tokens used by the completion, or ``None`` when not reported
        (e.g. a degraded call that never reached the wire).
    degraded:
        ``True`` iff the call fell back / never completed against the perception
        seam (a dead endpoint, request error, or overflow) instead of actually
        completing. Default ``False``.
    """

    point: str
    latency: Optional[float] = None
    tokens: Optional[int] = None
    degraded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "point": self.point,
            "latency": self.latency,
            "tokens": self.tokens,
            "degraded": self.degraded,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SensesRecord":
        """Coerce a raw ``SensesRecord``-shaped mapping read back from an artifact.

        ``latency``/``tokens`` are best-effort numeric coercions: a value that
        cannot be parsed as ``float``/``int`` falls back to ``None`` rather than
        raising and aborting the whole ``TaskResult.from_dict`` call.
        ``point``/``degraded`` still survive from the rest of the entry.
        """
        return cls(
            point=str(data.get("point", "")),
            latency=_coerce_float(data.get("latency")),
            tokens=_coerce_int(data.get("tokens")),
            degraded=bool(data.get("degraded", False)),
        )


@dataclass
class SensesBlock:
    """The perception record for a work item.

    A block of shape ``{mode, packet, records}`` recorded on
    ``TaskResult.senses``: ``mode`` names how the cortex/senses split resolved
    (e.g. ``"split"`` when a perception seam interpreted the request, or
    ``"cortex-only"`` when it did not), ``packet`` is the :class:`ContextPacket`
    the perception seam produced (or ``None``), and ``records`` is the ordered
    list of per-invocation :class:`SensesRecord` entries.

    A run with no perception involvement leaves ``TaskResult.senses`` at
    ``None``, so the key is omitted entirely.

    ONE SHARED SHAPE ACROSS EVERY SURFACE: an interactive session, an attached
    talk lane, a background run and a one-shot run all record their beats (ack,
    proactive updates, clarify, guidance relay) into this SAME dataclass — the
    SAME ``records``/``chat``/``injections`` fields and the SAME
    :data:`SENSES_CHAT_KINDS` vocabulary. No surface defines its own record type;
    a surface that needs a genuinely new beat extends THIS shape, never a
    parallel one.

    ``injections`` records every APPLIED guidance injection
    (``{text, at, source}``, ``at`` a wall-clock float — never estimated);
    ``chat`` folds the operator-facing exchanges
    (``{message, answer, kind, ...}``) so a mid-run conversation is
    reconstructable from the artifact alone. Both are omit-when-empty. Each
    ``chat`` entry MAY carry an optional ``"kind"`` naming which exchange
    produced it (``"talk"`` is implied when absent, so a pre-existing entry
    keeps its meaning); ``chat`` stays a list of plain dicts and
    (de)serialization passes every entry through verbatim.
    """

    mode: str
    packet: Optional[ContextPacket] = None
    records: list[SensesRecord] = field(default_factory=list)
    injections: list[dict[str, Any]] = field(default_factory=list)
    chat: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "mode": self.mode,
            "packet": self.packet.to_dict() if self.packet is not None else None,
            "records": [r.to_dict() for r in self.records],
        }
        # Omit-when-empty: a block with no live lane keeps the smaller shape.
        if self.injections:
            out["injections"] = [dict(entry) for entry in self.injections]
        if self.chat:
            out["chat"] = [dict(entry) for entry in self.chat]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SensesBlock":
        """Coerce a raw ``SensesBlock``-shaped mapping read back from an artifact.

        ``packet`` is parsed only when it is a mapping (a malformed non-dict
        packet degrades to ``None``); malformed (non-dict) ``records`` /
        ``injections`` / ``chat`` entries are dropped rather than raising.
        """
        raw_packet = data.get("packet")
        return cls(
            mode=str(data.get("mode", "")),
            packet=ContextPacket.from_dict(raw_packet) if isinstance(raw_packet, dict) else None,
            records=[
                SensesRecord.from_dict(entry)
                for entry in _as_sequence(data.get("records"))
                if isinstance(entry, dict)
            ],
            injections=[
                dict(entry)
                for entry in _as_sequence(data.get("injections"))
                if isinstance(entry, dict)
            ],
            chat=[
                dict(entry) for entry in _as_sequence(data.get("chat")) if isinstance(entry, dict)
            ],
        )
