"""The constants and shared state of :mod:`embodiment.continuity`."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any, Optional, Union

# --- the d2 imports: module scope, guarded, never lazy ----------------------
#
# Module scope IS the deviation's content — d2 chose base dependencies over the
# optional-extra/lazy-import alternative. The guard is not a hedge against that
# choice; it is what keeps each subsystem individually optional at *runtime*, so
# a broken sibling install degrades to a recorded no-continuity mode instead of
# breaking ``import embodiment`` for a host that never touches continuity.
# ``Exception`` rather than ``ImportError``: a half-installed dependency can
# fail at module-exec time in ways that are not ImportError, and none of them
# are worth breaking a host's import for.
try:
    from eidetic.memory.backend import get_backend as _eidetic_get_backend
    from eidetic.memory.record import Record as _EideticRecord
    from eidetic.memory.scope import Scope as _EideticScope
    from eidetic.memory.scoring import signal_strength as _eidetic_signal_strength
except Exception as exc:  # pragma: no cover - exercised via monkeypatch, not a real break
    _eidetic_get_backend = None  # type: ignore[assignment]
    _EideticRecord = None  # type: ignore[assignment,misc]
    _EideticScope = None  # type: ignore[assignment,misc]
    _eidetic_signal_strength = None  # type: ignore[assignment]
    _EIDETIC_IMPORT_ERROR: Optional[str] = f"{type(exc).__name__}: {exc}"
else:
    _EIDETIC_IMPORT_ERROR = None

# Graph traversal is guarded SEPARATELY, and the separation is the point.
#
# ``eidetic.memory.traverse`` arrived in eidetic-cli 0.13.0; the floor this
# package declares is ``eidetic-cli>=0.12``. Folding this import into the block
# above would mean a 0.12 install loses **all** of memory — one optional new
# symbol failing would null ``_eidetic_get_backend`` and every recall, remember
# and lifecycle checkpoint with it. That is the difference between "graph
# enrichment is unavailable" and "the memory subsystem is gone", and claim c35
# binds the first: a rig with only flat recall must run the whole path end to
# end. Measured, not theorised — collapsing the two took 65 tests down on a
# 0.12.1 install.
try:
    from eidetic.memory.traverse import discover as _eidetic_discover
except Exception as exc:  # pragma: no cover - absent on eidetic < 0.13
    _eidetic_discover = None  # type: ignore[assignment]
    _TRAVERSE_IMPORT_ERROR: Optional[str] = f"{type(exc).__name__}: {exc}"
else:
    _TRAVERSE_IMPORT_ERROR = None

try:
    from coherence.assess import assess as _coherence_assess
except Exception as exc:  # pragma: no cover - exercised via monkeypatch, not a real break
    _coherence_assess = None  # type: ignore[assignment]
    _COHERENCE_IMPORT_ERROR: Optional[str] = f"{type(exc).__name__}: {exc}"
else:
    _COHERENCE_IMPORT_ERROR = None


def eidetic_import_error() -> Optional[str]:
    """Why eidetic did not import, or ``None``: read when called, so a replaced value holds."""
    return _EIDETIC_IMPORT_ERROR


def coherence_import_error() -> Optional[str]:
    """Why coherence did not import, or ``None``: read when called, so a replaced value holds."""
    return _COHERENCE_IMPORT_ERROR


def eidetic_backend_getter() -> Any:
    """eidetic's ``get_backend`` (``None`` when eidetic did not import), read when called."""
    return _eidetic_get_backend


_StrPath = Union[str, "os.PathLike[str]"]


#: A batch embedder, ``list[str] -> list[list[float]]``. Threaded straight into
#: coherence; this module never calls it and never inspects a vector.
EmbedSeam = Callable[[list[str]], list[list[float]]]


# --- scope/visibility conventions, pinned per eidetic docs/contract.md §4 ---

#: Matches eidetic's own ``--scope`` argparse default (``remember``/``recall``
#: both default to ``"default"``). Not a naming policy — a caller building a
#: checkpoint (t14) is expected to pass the repo's resolved identity scope;
#: this is only the fallback when none is supplied, kept identical to what
#: eidetic itself would do.
DEFAULT_SCOPE = "default"


#: docs/contract.md §2: "Default: `public`, for in-repo team-shared records."
#: Pinned here explicitly (rather than relying on eidetic's default silently
#: agreeing) so a future divergence is caught by this module's drift test
#: instead of discovered by a misrouted record.
DEFAULT_VISIBILITY = "public"


#: docs/contract.md §1: "One agent-personal scope per repo, named by that
#: repo's culture.yaml top-level agent suffix." Documentary only: this module
#: never reads culture.yaml itself (that is :mod:`embodiment.identity`'s seam,
#: a layer up) — it records the convention so the drift test can pin it and so
#: a caller knows what a ``scope`` argument means.
SCOPE_NAMING_CONVENTION = "culture.yaml-suffix-per-repo"


#: docs/contract.md §2: private is one explicit ``visibility="private"`` away
#: from the public default — never silently inferred. Honoured by construction:
#: :data:`DEFAULT_VISIBILITY` is ``"public"`` and every private write requires
#: the caller to say so.
PRIVATE_REQUIRES_EXPLICIT_FLAG = True


DEFAULT_TOP_K = 5


#: eidetic's own recall defaults, mirrored so this seam behaves like the CLI it
#: replaced. ``hybrid`` touches the embed server; ``exact``/``keyword`` are
#: fully offline (``eidetic/memory/scoring.py``).
DEFAULT_MODE = "hybrid"


DEFAULT_ALPHA = 0.5


DEFAULT_BACKEND = "files"


# --- continuity mode vocabulary (issue #2: "recorded no-continuity mode") ---

FULL_CONTINUITY = "full"


PARTIAL_CONTINUITY = "partial"


NO_CONTINUITY = "no-continuity"


# --- degradation code vocabulary (stable, machine-branchable tokens) --------
#
# Adapted from the subprocess vocabulary. ``cli-not-found`` became
# ``import-failed``; ``nonzero-exit``/``launch-error`` collapsed into
# ``subsystem-error``; ``malformed-json`` became ``malformed-result`` (there is
# no JSON on the wire any more); ``timeout`` is gone entirely because an
# in-process call cannot honestly claim one.

#: The subsystem's package could not be imported (missing or broken install).
CODE_IMPORT_FAILED = "import-failed"


#: No ``data_dir`` was supplied — trap #1's refusal, raised before any work.
CODE_NO_STORAGE_ANCHOR = "no-storage-anchor"


#: The sibling library raised. ``Degradation.exception`` names the type.
CODE_SUBSYSTEM_ERROR = "subsystem-error"


#: The sibling library returned a shape this seam cannot read.
CODE_MALFORMED_RESULT = "malformed-result"


#: The caller's record is missing required keys or is not a mapping.
CODE_INVALID_RECORD = "invalid-record"


#: Trap #2 — a successful assess report with a non-empty ``unavailable`` map.
CODE_DOMAIN_UNAVAILABLE = "domain-unavailable"


#: coherence could not read the artifact (missing, a directory, bad encoding).
CODE_ARTIFACT_UNREADABLE = "artifact-unreadable"


#: Recall succeeded but its passive write-back did not; records are still returned.
CODE_REINFORCE_FAILED = "reinforce-failed"


#: :func:`archive` found no record with that id in the given scope and
#: visibility. Not an error in the store — a fact about it.
CODE_RECORD_NOT_FOUND = "record-not-found"


#: :func:`archive` found the record already ``archived``; nothing was written.
CODE_ALREADY_ARCHIVED = "already-archived"


#: eidetic's own lifecycle value for a record that is kept but never served.
#: Its ``memory/lifecycle.py`` marks records with this string and the CLI
#: filters on it; this seam writes the same value and never invents another.
LIFECYCLE_ARCHIVED = "archived"


# Cap on reason text lifted from a subsystem's exception, so a runaway message
# cannot blow up a host's log or artifact.
_MAX_REASON_LEN = 500


# Environment keys the store pin touches. ``EIDETIC_DATA_DIR`` is the one this
# module sets; ``DR_DATA_DIR`` is written by eidetic's own ``_bridge_env`` on
# every store operation and never restored by it. Over a subprocess boundary
# that leak was invisible; in-process it would outlive the call, so both are
# saved and restored.
_STORE_ENV_KEYS = ("EIDETIC_DATA_DIR", "DR_DATA_DIR")


# Serialises this module's own eidetic calls so two threads cannot interleave
# their store pins. See :func:`_pinned_store` for what this does and does not
# protect.
_STORE_LOCK = threading.RLock()
