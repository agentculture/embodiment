"""The probe and storage-pin helpers of :mod:`embodiment.continuity`."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from embodiment.continuity_common import (
    _MAX_REASON_LEN,
    _STORE_ENV_KEYS,
    _STORE_LOCK,
    CODE_IMPORT_FAILED,
    CODE_MALFORMED_RESULT,
    CODE_NO_STORAGE_ANCHOR,
    CODE_SUBSYSTEM_ERROR,
    _facade,
    _StrPath,
)
from embodiment.continuity_outcomes import ContinuityStatus, Degradation

# ---------------------------------------------------------------------------
# Availability probes
# ---------------------------------------------------------------------------


def eidetic_available() -> bool:
    """``True`` iff ``eidetic``'s memory API imported cleanly at module load."""
    return _facade()._EIDETIC_IMPORT_ERROR is None


def coherence_available() -> bool:
    """``True`` iff ``coherence``'s assess engine imported cleanly at module load."""
    return _facade()._COHERENCE_IMPORT_ERROR is None


def probe() -> ContinuityStatus:
    """Cheap availability check for both continuity subsystems.

    Does no work and touches no store — it reports the outcome of the guarded
    module-scope imports. A missing subsystem is itself a recorded
    :class:`Degradation` (never a silent ``False``), so a caller reading only
    ``ContinuityStatus.degradations`` still sees what is missing, and *why*,
    without inspecting the booleans separately.
    """
    degradations: list[Degradation] = []
    if _facade()._EIDETIC_IMPORT_ERROR is not None:
        degradations.append(
            _import_degradation("eidetic", "probe", _facade()._EIDETIC_IMPORT_ERROR)
        )
    if _facade()._COHERENCE_IMPORT_ERROR is not None:
        degradations.append(
            _import_degradation("coherence", "probe", _facade()._COHERENCE_IMPORT_ERROR)
        )
    return ContinuityStatus(
        eidetic_available=eidetic_available(),
        coherence_available=coherence_available(),
        degradations=tuple(degradations),
    )


# ---------------------------------------------------------------------------
# Degradation constructors (private)
# ---------------------------------------------------------------------------


def _import_degradation(subsystem: str, stage: str, error: str) -> Degradation:
    return Degradation(
        subsystem=subsystem,
        stage=stage,
        code=CODE_IMPORT_FAILED,
        reason=f"{subsystem} could not be imported: {error}"[:_MAX_REASON_LEN],
    )


def _error_degradation(
    subsystem: str, stage: str, exc: BaseException, *, code: str = CODE_SUBSYSTEM_ERROR
) -> Degradation:
    reason = str(exc) or type(exc).__name__
    return Degradation(
        subsystem=subsystem,
        stage=stage,
        code=code,
        reason=reason[:_MAX_REASON_LEN],
        exception=type(exc).__name__,
    )


def _malformed_degradation(subsystem: str, stage: str, reason: str) -> Degradation:
    return Degradation(
        subsystem=subsystem,
        stage=stage,
        code=CODE_MALFORMED_RESULT,
        reason=reason[:_MAX_REASON_LEN],
    )


def _usable_anchor(data_dir: Any) -> Optional[Path]:
    """Return the store anchor as an absolute path, or ``None`` if unusable.

    ``data_dir is None`` was the only check here until an independent review of
    this branch pointed out the gap: an EMPTY string passes ``is not None``, and
    an empty ``EIDETIC_DATA_DIR`` almost certainly reads as *unset*, dropping
    eidetic back to the git-toplevel probe — the precise leak the anchor exists
    to prevent, reached through a different door.

    A relative path is resolved rather than refused. A caller passing ``"."``
    has pinned the store deliberately; leaving it relative would make the pin
    depend on the process's working directory, which is the ambiguity being
    removed.
    """
    if data_dir is None:
        return None
    text = str(data_dir).strip()
    if not text:
        return None
    return Path(text).expanduser().resolve()


def _storage_anchor_degradation(stage: str) -> Degradation:
    """Trap #1's refusal.

    Left unpinned, eidetic resolves a *public* write to the store directory
    inside whatever git repo the host process happens to be running in — so the
    host's memories would be committed into someone else's checkout. Rather
    than guess, this seam refuses and says so.

    The ``reason`` stays terse on purpose: a degradation reason is a short,
    machine-adjacent label a host will log or render, not the place for the
    essay. The essay is here and in the module docstring.
    """
    return Degradation(
        subsystem="eidetic",
        stage=stage,
        code=CODE_NO_STORAGE_ANCHOR,
        reason=(
            "no data_dir was supplied; refusing to touch the memory store with an "
            "unpinned location, which would resolve against the ambient git repo"
        ),
    )


# ---------------------------------------------------------------------------
# Trap #1 — the store pin
# ---------------------------------------------------------------------------


@contextmanager
def _pinned_store(data_dir: _StrPath) -> Iterator[None]:
    """Pin eidetic's store to *data_dir* for the duration of the block.

    ``EIDETIC_DATA_DIR`` is eidetic's only explicit store-location input, and it
    is the *first* thing both ``_resolve_write_dir`` and ``_candidate_read_dirs``
    consult — setting it short-circuits the ``git rev-parse --show-toplevel``
    probe entirely, for reads and writes, public and private alike. That is
    exactly what trap #1 needs: no ambient cwd can influence where a record
    lands.

    Both :data:`_STORE_ENV_KEYS` are snapshotted and restored in a ``finally``,
    so the host's environment is byte-identical afterwards whether the block
    returned or raised. ``DR_DATA_DIR`` is included because eidetic's own
    ``_bridge_env`` writes it on every store operation and never restores it —
    a leak that only becomes visible once the call is in-process.

    **Residual caveat, stated rather than hidden:** ``os.environ`` is
    process-global. :data:`_STORE_LOCK` serialises *this module's* eidetic
    calls, so embodiment can never race itself, but it cannot stop a third
    party from reading ``EIDETIC_DATA_DIR`` from another thread inside the
    window. That risk is inherent to eidetic's env-var-based store selection
    and cannot be closed from this side; the window is kept as short as
    possible instead.
    """
    with _STORE_LOCK:
        saved = {key: os.environ.get(key) for key in _STORE_ENV_KEYS}
        os.environ["EIDETIC_DATA_DIR"] = str(data_dir)
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
