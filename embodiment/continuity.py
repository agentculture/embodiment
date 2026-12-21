"""embodiment.continuity — the in-process seam to eidetic and coherence.

Issue #2 names the shape: "an embodiment without memory is a sequence of
awakenings; an embodiment without coherence is a sequence of plausible but
potentially different selves." Memory (recall, provenance, ageing) belongs to
``eidetic-cli``; the relationship between memory and the present (quality,
meaning, investiture) belongs to ``coherence-cli``. **This module owns
neither** — no store, no scoring, no embedding logic lives here. It owns only
the seam: a call in, a sibling library call out, and an honestly-labelled
result back. Task t14 builds the lifecycle checkpoints (before consequential
action / before final completion / before durable memory) on top of this seam;
this module implements none of that policy.

Deviation d2 — why these are base dependencies now
---------------------------------------------------
This module used to shell out to the ``eidetic`` and ``coherence`` binaries
precisely so that ``embodiment``'s ``[project].dependencies`` could stay ``[]``
(constraint C1). **Deviation d2 reversed that decision, deliberately and with
the cost stated up front.** Both packages are now ordinary base dependencies,
imported at module scope and called directly.

What that buys: real Python objects instead of a JSON round-trip, an injectable
``embed_fn`` (so coherence can be exercised offline), no process-spawn cost per
boundary, and — most importantly — type-checkable, greppable coupling instead
of an argv contract that drifts silently.

What it costs, and this is not hypothetical:

* ``pip install embodiment`` now pulls ``eidetic-cli`` →
  ``data-refinery-cli[store]`` → **neo4j + pymongo**, plus ``coherence-cli`` →
  **numpy + httpx**, plus ``events-cli`` → **paho-mqtt**.
* Importing ``embodiment.continuity`` now transitively imports third-party
  modules. colleague's ``tests/test_zero_deps.py`` asserts its dependencies are
  *exactly* ``["agentfront>=…"]`` **and** that importing colleague adds no
  third-party top-level import — so **colleague cannot adopt embodiment until
  C1b is answered**. Whether colleague relaxes its one-base-dependency rule is
  now a hard prerequisite for the seam proposal, not an open question.

``tests/test_zero_deps.py`` in this repo is the human gate on that list: the
approved dependency set and the exact set of third-party modules an import
introduces are both pinned, and *any* delta in either direction fails until a
human updates the pin on purpose.

Each subsystem is still **optional at runtime**. The module-scope imports are
guarded, so a missing or broken ``eidetic``/``coherence`` install degrades to a
recorded no-continuity mode instead of breaking ``import embodiment``.

The two silent-corruption traps, restated for in-process
----------------------------------------------------------
The traps did not go away when the subprocess did. They changed shape.

1. **eidetic's store resolution is cwd-dependent, and there is no longer a
   subprocess cwd to pin.** ``eidetic``'s ``_resolve_write_dir``
   (``eidetic/memory/backend.py``) resolves in this order: an explicit
   ``EIDETIC_DATA_DIR`` override wins unconditionally; otherwise a *public*
   record inside a git repo lands in ``<repo-root>/.eidetic/memory``
   (**committed, team-shared**); otherwise ``$HOME/.eidetic/memory``. The
   git-toplevel probe runs against ``os.getcwd()`` — which, in-process, is the
   **host application's** cwd. A host that happens to start inside a git
   checkout would silently commit its agent's memories into that repo.

   Over the CLI this was controllable two ways: ``EIDETIC_DATA_DIR``, or an
   explicit subprocess ``cwd``. In-process only the first survives — pinning
   ``os.chdir()`` would be a process-global race, and computing
   ``<repo>/.eidetic/memory`` here would mean encoding eidetic's private store
   layout in embodiment, which is exactly the "reimplement, don't compose"
   failure this module exists to avoid. So **``data_dir`` is the sole anchor
   and it is mandatory**: :func:`remember` and :func:`recall` refuse — with a
   recorded :data:`CODE_NO_STORAGE_ANCHOR` degradation, before touching
   eidetic at all — when it is absent. It never defaults to ``os.getcwd()``.
   The pin is applied through :func:`_pinned_store`, which sets the override,
   holds it for exactly the duration of the call, and restores the host's
   environment afterwards in a ``finally`` (see that function for the residual
   process-global caveat).

2. **``coherence.assess`` reports partial availability in its payload, not its
   return.** Over the CLI it exited ``0`` with an ``unavailable`` map naming
   what could not run. In-process the same fact wears different clothes: the
   call **returns normally** and names the gap in the returned dict. A dead
   embedding endpoint is a *successful* return carrying
   ``unavailable={"meaning": …, "investiture": …}`` (``coherence/assess.py``:
   "Partial availability is success, not failure"). **Never infer success from
   "it didn't raise."** :func:`assess` always reads the returned structure and
   records a :class:`Degradation` when ``unavailable`` is non-empty.
   ``AssessOutcome.ok`` stays ``True`` (a usable report WAS produced) while
   ``AssessOutcome.degradation`` makes the partial coverage visible to the
   host, never silent.

Where the in-process API differs from what the CLI contract implied
--------------------------------------------------------------------
Documented rather than papered over:

* **``repo_path`` is gone.** It meant "run eidetic's git probe from here",
  which required a subprocess cwd. See trap #1.
* **``Degradation.exit_code`` is gone**, replaced by
  :attr:`Degradation.exception` (the exception class name). There is no exit
  code in-process, and inventing one would be a lie.
* **There is no timeout.** The subprocess adapter bounded a hung CLI with
  ``subprocess.run(timeout=…)``. An in-process call cannot be bounded without
  a watchdog thread or a signal, and this module will not pretend otherwise.
  A host that needs a hard bound must impose it at its own boundary.
* **coherence's file I/O errors now surface here.** ``coherence.assess.assess``
  deliberately lets ``FileNotFoundError``/``IsADirectoryError``/
  ``UnicodeDecodeError``/``OSError`` propagate — converting them is "the CLI's
  job, not this engine's". In-process **embodiment is that boundary**, so it
  catches them and records :data:`CODE_ARTIFACT_UNREADABLE`.
* **``added_by`` is never inferred.** eidetic's ``remember`` CLI stamps it from
  *its own* ``culture.yaml``; reached in-process that would stamp eidetic's
  identity onto embodiment's records. The caller supplies it, or it stays
  ``None`` — identity resolution is :mod:`embodiment.identity`'s job, a layer up.
* **``lifecycle`` rides through on every path.** eidetic's CLI honours it only
  on the inline-scope branch; this seam threads it uniformly.

Constraint C3 in one sentence: every degradation records a host-visible
transition; nothing here degrades silently, and nothing here raises into the
host's main path — every public entry point returns a value even when a
subsystem is missing, misconfigured, raises, or answers with the wrong shape.
``KeyboardInterrupt``/``SystemExit`` are the deliberate exception: "never
raise" means never raise *errors*, not never yield control.

Scope/visibility conventions (eidetic ``docs/contract.md`` §4)
-----------------------------------------------------------------
eidetic's contract doc tells every consumer to pin its hardcoded
scope/visibility defaults with its OWN drift test rather than trusting they
happen to agree (§4). Importing eidetic instead of shelling out to it does not
retire that advice — it raises the stakes, because the flags are now Python
defaults rather than argv this module builds. Two defaults are pinned, both
copied from that document rather than invented independently:

* :data:`DEFAULT_VISIBILITY` ``= "public"`` — §2's ``default_visibility``.
* :data:`SCOPE_NAMING_CONVENTION` — §1's naming rule (documentary: this module
  does not resolve a repo's ``culture.yaml`` suffix itself — that is
  :mod:`embodiment.identity`'s job — it only records what convention a caller's
  ``scope`` argument is expected to follow).

``tests/test_continuity.py`` is this module's own drift test per §4.

What t14 builds on top
-----------------------
:func:`probe` gives a checkpoint policy a single, cheap availability read
(``ContinuityStatus.mode`` — :data:`FULL_CONTINUITY`, :data:`PARTIAL_CONTINUITY`
or :data:`NO_CONTINUITY`) without doing any real work. :func:`remember`,
:func:`recall` and :func:`assess` are the three seam calls a checkpoint invokes;
none of them decide *when* to fire (that is t14's lifecycle policy), and none of
them decide *what permission* an action has (coherence answers whether an action
makes sense; the capability layer — outside this module entirely — decides
whether it is permitted).
"""

from __future__ import annotations

import os  # noqa: F401
from typing import Optional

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

__all__ = [
    "DEFAULT_SCOPE",
    "DEFAULT_VISIBILITY",
    "DEFAULT_TOP_K",
    "DEFAULT_MODE",
    "DEFAULT_ALPHA",
    "DEFAULT_BACKEND",
    "SCOPE_NAMING_CONVENTION",
    "PRIVATE_REQUIRES_EXPLICIT_FLAG",
    "FULL_CONTINUITY",
    "PARTIAL_CONTINUITY",
    "NO_CONTINUITY",
    "CODE_IMPORT_FAILED",
    "CODE_NO_STORAGE_ANCHOR",
    "CODE_SUBSYSTEM_ERROR",
    "CODE_MALFORMED_RESULT",
    "CODE_INVALID_RECORD",
    "CODE_DOMAIN_UNAVAILABLE",
    "CODE_ARTIFACT_UNREADABLE",
    "CODE_REINFORCE_FAILED",
    "CODE_RECORD_NOT_FOUND",
    "CODE_ALREADY_ARCHIVED",
    "LIFECYCLE_ARCHIVED",
    "Degradation",
    "RememberOutcome",
    "RecallOutcome",
    "ArchiveOutcome",
    "AssessOutcome",
    "ContinuityStatus",
    "eidetic_available",
    "coherence_available",
    "probe",
    "remember",
    "recall",
    "archive",
    "assess",
    "traverse",
    "traverse_available",
    "TraverseOutcome",
]

from embodiment.continuity_assess import (  # noqa: F401
    assess,
)
from embodiment.continuity_common import (  # noqa: F401
    _MAX_REASON_LEN,
    _STORE_LOCK,
    CODE_ALREADY_ARCHIVED,
    CODE_ARTIFACT_UNREADABLE,
    CODE_DOMAIN_UNAVAILABLE,
    CODE_IMPORT_FAILED,
    CODE_INVALID_RECORD,
    CODE_MALFORMED_RESULT,
    CODE_NO_STORAGE_ANCHOR,
    CODE_RECORD_NOT_FOUND,
    CODE_REINFORCE_FAILED,
    CODE_SUBSYSTEM_ERROR,
    DEFAULT_ALPHA,
    DEFAULT_BACKEND,
    DEFAULT_MODE,
    DEFAULT_SCOPE,
    DEFAULT_TOP_K,
    DEFAULT_VISIBILITY,
    FULL_CONTINUITY,
    LIFECYCLE_ARCHIVED,
    NO_CONTINUITY,
    PARTIAL_CONTINUITY,
    PRIVATE_REQUIRES_EXPLICIT_FLAG,
    SCOPE_NAMING_CONVENTION,
    _StrPath,
)
from embodiment.continuity_outcomes import (  # noqa: F401
    ArchiveOutcome,
    AssessOutcome,
    ContinuityStatus,
    Degradation,
    RecallOutcome,
    RememberOutcome,
)
from embodiment.continuity_read import (  # noqa: F401
    archive,
    recall,
)
from embodiment.continuity_support import (  # noqa: F401
    _error_degradation,
    _import_degradation,
    _pinned_store,
    _usable_anchor,
    coherence_available,
    eidetic_available,
    probe,
)
from embodiment.continuity_traverse import (  # noqa: F401
    TraverseOutcome,
    traverse,
    traverse_available,
)
from embodiment.continuity_write import (  # noqa: F401
    _reinforce,
    remember,
)
