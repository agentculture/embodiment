"""The constants and the degradation record of :mod:`embodiment.perception`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: The invocation-point label recorded on a clean/degraded SensesRecord.
INTAKE_POINT = "perception-intake"


#: Mirrors ContextPacket's own ack cap (embodiment/contract.py's _MAX_ACK_LEN).
#: Reimplemented locally rather than imported: that constant is a private
#: module attribute of contract.py, and duplicating one small int keeps this
#: module's coercions self-contained rather than reaching into contract.py's
#: internals.
_MAX_ACK_LEN = 500


#: Cap on one degradation's reason text, as every sibling lane caps its own.
_MAX_REASON_LEN = 500


#: The FIVE ContextPacket fields perception may legitimately fill from a
#: completion's JSON — deliberately excludes "original". This is read by
#: _extract_fields below; nothing in this module ever does
#: ``data.get("original")``.
_KNOWN_FIELDS = ("interpretation", "confidence", "task_type", "omissions", "ack")


# ── degradation vocabulary (C3) ───────────────────────────────────────────────

#: The injected ``interpret`` seam raised. All three of the build brief's
#: *transport* fault classes land here identically — a dead port, a request
#: error, and an overflow reported by the completion layer — because the seam
#: reports them the same way (an exception) and the host's recourse is the same.
DEGRADED_SEAM_FAULT = "perception-seam-failed"


#: The seam returned, but with no usable completion text: ``None``, a non-string,
#: an empty/whitespace-only body, or an object with no readable ``content``. The
#: call happened; the answer did not.
DEGRADED_CONTENT_ABSENT = "perception-content-absent"


#: Text came back and is not a JSON object — lossy/truncated JSON, prose, or a
#: JSON list — even after :func:`_unfence` normalisation. The model spoke; the
#: protocol did not hold.
DEGRADED_PAYLOAD_UNREADABLE = "perception-payload-unreadable"


#: A JSON object parsed cleanly and carries no interpretation. The exact silent
#: case embodiment#15 found: fields empty, record claiming health. Named for the
#: *field* that is missing rather than for the payload, because that is what a
#: host must not mistake for "the operator said nothing interpretable".
DEGRADED_INTERPRETATION_EMPTY = "perception-interpretation-empty"


#: The markdown code-fence marker, in both the opening and closing position.
_FENCE = "```"


#: Longest run of characters accepted as a fence's language tag (``json``,
#: ``JSON``, ``json5``). Anything longer, or containing whitespace, is treated
#: as payload that began on the fence's own line rather than as a tag.
_MAX_LANGUAGE_TAG = 16


@dataclass(frozen=True)
class PerceptionDegradation:
    """One recorded, host-visible intake degradation (constraint C3).

    Field-for-field a prefix of :class:`embodiment.loop.LoopDegradation` and
    :class:`embodiment.muse.MuseDegradation` — ``code`` is the stable machine
    token a host branches on, ``reason`` is short human-readable cause — so the
    degradation ledger folds one shape rather than yet another. It carries no
    ``step_index``/``model_turns``: intake happens before any loop step exists,
    and stamping a ``0`` there would claim a step that never ran.
    """

    code: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "reason": self.reason}


# ── internals ────────────────────────────────────────────────────────────────


class _IntakeFault(Exception):
    """A fault this module diagnosed itself, carrying its own degradation code.

    Private control flow, not an API: it exists so the parse helpers can name
    *which* fault class fired without every helper needing the packet, the
    record and the sink in scope.
    """

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
