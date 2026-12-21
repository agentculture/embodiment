"""Coherence assessment of :mod:`embodiment.continuity`."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Optional

from embodiment.continuity_common import (
    _MAX_REASON_LEN,
    CODE_ARTIFACT_UNREADABLE,
    CODE_DOMAIN_UNAVAILABLE,
    EmbedSeam,
    _facade,
    _StrPath,
)
from embodiment.continuity_outcomes import AssessOutcome, Degradation
from embodiment.continuity_support import (
    _error_degradation,
    _import_degradation,
    _malformed_degradation,
)

# ---------------------------------------------------------------------------
# coherence seam — assess
# ---------------------------------------------------------------------------

# The file-read failures coherence's engine deliberately lets propagate. Mirrors
# ``coherence.cli._commands._artifact_io.FILE_ERRORS`` — in-process, embodiment
# is the boundary that converts them (see the module docstring).
_ARTIFACT_ERRORS = (FileNotFoundError, IsADirectoryError, UnicodeDecodeError, OSError)


def assess(
    path: _StrPath,
    *,
    embed_fn: Optional[EmbedSeam] = None,
    reference_date: Optional[date] = None,
) -> AssessOutcome:
    """Run every applicable coherence domain on the artifact at *path*.

    Trap #2 (the point of this function): ``coherence.assess`` **returns
    normally** when the embedding endpoint is unreachable — it names the
    affected domains in the report's ``unavailable`` map rather than raising.
    This function ALWAYS reads that field and records a :class:`Degradation`
    (:data:`CODE_DOMAIN_UNAVAILABLE`) whenever it is non-empty, regardless of
    the call having succeeded. ``AssessOutcome.ok`` alone must never be read as
    "nothing degraded".

    *embed_fn* is coherence's own injection seam, passed straight through; left
    unset, coherence uses its real HTTP embedder. *reference_date* defaults to
    today, matching coherence's CLI: its engine never reads the clock, so the
    boundary supplies the date — and in-process that boundary is here.

    Unlike :func:`remember`/:func:`recall`, no storage anchor is required:
    coherence reads *path* and talks to an embedding endpoint; it has no
    cwd-dependent store to land in.

    Never raises — a missing subsystem, an unreadable artifact, an engine error
    or a malformed report all degrade to ``AssessOutcome(ok=False, …)``.
    """
    if _facade()._COHERENCE_IMPORT_ERROR is not None:
        return AssessOutcome(
            ok=False,
            domains={},
            unavailable={},
            degradation=_import_degradation(
                "coherence", "assess", _facade()._COHERENCE_IMPORT_ERROR
            ),
        )

    kwargs: dict[str, Any] = {
        "reference_date": reference_date if reference_date is not None else date.today()
    }
    if embed_fn is not None:
        kwargs["embed_fn"] = embed_fn

    try:
        report = _facade()._coherence_assess(path, **kwargs)
    except _ARTIFACT_ERRORS as exc:
        return AssessOutcome(
            ok=False,
            domains={},
            unavailable={},
            degradation=_error_degradation(
                "coherence", "assess", exc, code=CODE_ARTIFACT_UNREADABLE
            ),
        )
    except Exception as exc:  # noqa: BLE001  # an engine failure never reaches the host
        return AssessOutcome(
            ok=False,
            domains={},
            unavailable={},
            degradation=_error_degradation("coherence", "assess", exc),
        )

    if not isinstance(report, Mapping):
        return AssessOutcome(
            ok=False,
            domains={},
            unavailable={},
            degradation=_malformed_degradation(
                "coherence",
                "assess",
                f"expected a report mapping, got {type(report).__name__}",
            ),
        )

    raw_unavailable = report.get("unavailable")
    unavailable = dict(raw_unavailable) if isinstance(raw_unavailable, Mapping) else {}
    raw_domains = report.get("domains")
    domains = dict(raw_domains) if isinstance(raw_domains, Mapping) else {}

    degradation: Optional[Degradation] = None
    if unavailable:
        # Trap #2: the call already returned successfully — that is precisely
        # why this branch reads the payload, never the absence of an exception.
        # A verdict with SOME domain unavailable is still ``ok`` (a usable,
        # partial report), but the degradation makes the gap visible to the
        # host instead of silently passing as a clean run.
        names = ", ".join(sorted(unavailable))
        degradation = Degradation(
            subsystem="coherence",
            stage="assess",
            code=CODE_DOMAIN_UNAVAILABLE,
            reason=f"domain(s) unavailable: {names}"[:_MAX_REASON_LEN],
        )

    return AssessOutcome(
        ok=True,
        domains=domains,
        unavailable=unavailable,
        degradation=degradation,
        raw=dict(report),
    )
