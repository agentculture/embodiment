"""The constants and shared state of :mod:`embodiment.continuity`."""

from __future__ import annotations

import importlib
import os
import threading
from collections.abc import Callable
from typing import Any, Union


def _facade() -> Any:
    """The :mod:`embodiment.continuity` module itself, looked up at call time.

    The guarded sibling imports (and their recorded import errors) live in that
    module and are patched there; code that moved to a sibling module reads them
    through here so a patch still reaches it.
    """
    return importlib.import_module("embodiment.continuity")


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
