"""embodiment — the loop and presence layer for an app with an AI presence.

**Library first, CLI second.** An app installs this package, supplies a model
seam plus IO callbacks, and gets the perceive → decide → act loop and the
presence pump that keeps the app feeling attended-to between acts::

    from embodiment import run, ToolExecutor, PresenceEngine

    outcome = run(complete, task, executor=my_executor, max_steps=20)
    print(outcome.result.summary, outcome.exit_reason)

This is **software presence, not a robot body** — an app gains a loop and a
presence, not physical embodiment. (In this mesh ``reachy-mini-cli`` owns the
body and ``reachy-lobes`` its local brain.)

Every public name below resolves **lazily** (:pep:`562`), so importing this
package costs nothing but this module: a consumer that only wants
:func:`~embodiment.loop.run` never pays to import the presence engine, and the
``embodiment`` CLI never pays to import the loop. Attribute access imports the
owning submodule once and caches the result in module globals, so every later
lookup is an ordinary attribute hit.

``__version__`` is lazy for the same reason — resolving it pulls
``importlib.metadata`` (and transitively ``email`` and ``inspect``), which is
the single largest import cost in this package and pure waste for a library
consumer that never reads a version string. (The CLI *does* read it, to build
``--version``, so the CLI still pays.)

Anything not re-exported here stays on its module —
``from embodiment import continuity`` then ``continuity.remember(...)``. The
continuity adapter's verbs (``remember`` / ``recall`` / ``assess`` / ``probe``)
are deliberately *not* hoisted: they read far too generically at package level,
and the seam a host actually injects is :data:`ContinuityFn` with the three
:data:`Boundary` points, which are re-exported.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

#: Submodules reachable as ``from embodiment import <name>``.
_SUBMODULES = frozenset(
    {
        "audio",
        "bus",
        "context",
        "continuity",
        "contract",
        "daemon",
        "events",
        "framing",
        "http",
        "identity",
        "loop",
        "media",
        "memory",
        "perception",
        "presence",
        "presence_engine",
        "realtime",
        "safe_reason",
        "senses_text",
        "session",
        "subagent",
        "tools",
        "turn",
        "voice",
    }
)

#: Modules that have LEFT the shipped reference architecture but stay readable.
#:
#: The muse was archived on 2026-08-03 (embodiment#53, deviations ``d2``/``d3``,
#: superseding confirmed claims ``c12`` and ``c32``), following ``d15``'s
#: muse-off reference rig. "Archived" here means *off the curated surface*, not
#: deleted and not deprecated: :mod:`embodiment.strategist_runner` was copied out
#: of ``muse_runner.py`` verbatim under the cite-don't-import policy, so the
#: source has to stay openable for the citation to mean anything, and a host
#: that wants counsel can still wire one.
#:
#: The practical difference is one of advertisement. These names resolve through
#: :func:`__getattr__` exactly as a curated submodule does, so
#: ``from embodiment import muse`` still works — but they are absent from
#: :data:`__all__`, absent from :func:`dir`, and none of the eighteen ``Muse*``
#: names they own is hoisted any more, so ``from embodiment import
#: ThreadedMuseRunner`` does not resolve. Reaching the archived lane means
#: naming it. ``tests/test_muse_archival.py`` holds the whole disposition.
ARCHIVED_SUBMODULES: tuple[str, ...] = ()

#: Every submodule :func:`__getattr__` will import — curated plus archived.
_RESOLVABLE = _SUBMODULES | frozenset(ARCHIVED_SUBMODULES)
#: Curated public name → owning submodule: see :mod:`embodiment._lazy_names` (a data module,
#: split out only to keep this file short).
from embodiment._lazy_names import _LAZY_NAMES  # noqa: E402

__all__ = [
    "__version__",
    "ARCHIVED_SUBMODULES",
    *sorted(_SUBMODULES),
    *sorted(_LAZY_NAMES),
]


def _resolve_version() -> str:
    """Read the installed distribution version, or ``0.0.0`` when unpackaged."""
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as pkg_version

    try:
        return pkg_version("embodiment")
    except PackageNotFoundError:  # pragma: no cover - editable install, no metadata
        return "0.0.0"


def __getattr__(name: str) -> Any:
    """Resolve a public name on first access (:pep:`562`), then cache it.

    Caching into ``globals()`` means only the *first* lookup pays the import;
    every later one is an ordinary module-attribute hit that never reaches here.
    """
    if name == "__version__":
        value: Any = _resolve_version()
    elif name in _RESOLVABLE:
        # `_RESOLVABLE`, not `_SUBMODULES`: an ARCHIVED module resolves exactly
        # as a curated one does. Archival costs advertisement, never reach —
        # that is what keeps `embodiment.strategist_runner`'s citation openable.
        value = importlib.import_module(f"{__name__}.{name}")
    else:
        module = _LAZY_NAMES.get(name)
        if module is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        value = getattr(importlib.import_module(f"{__name__}.{module}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Expose the curated surface to ``dir()`` and tab-completion."""
    return sorted(__all__)


if TYPE_CHECKING:  # pragma: no cover - type-checker visibility for the lazy names
    # `muse` and `muse_runner` are ARCHIVED (see `ARCHIVED_SUBMODULES`). They
    # are stubbed here anyway, and honestly: `__getattr__` resolves them at
    # runtime exactly as it resolves a curated submodule, so a consumer
    # type-checking against the archived lane should be able to see it. What
    # they are absent from is `__all__`, not the package.
    from embodiment import (  # noqa: F401
        audio,
        bus,
        context,
        continuity,
        contract,
        daemon,
        events,
        framing,
        http,
        identity,
        loop,
        media,
        memory,
        perception,
        presence,
        presence_engine,
        realtime,
        safe_reason,
        senses_text,
        session,
        subagent,
        tools,
        turn,
        voice,
    )
    from embodiment.contract import (  # noqa: F401
        ERROR,
        INCOMPLETE,
        OK,
        ContextPacket,
        ModelResponse,
        Step,
        Task,
        TaskResult,
        ToolCall,
        WorkAborted,
    )
    from embodiment.events import EventDegradation, EventEmitter  # noqa: F401
    from embodiment.framing import (  # noqa: F401
        ROLE_CORTEX,
        ROLE_MUSE,
        ROLE_SUBAGENT,
        Framing,
        frame_cortex,
        frame_muse,
        frame_subagent,
        is_configured,
        speaker_label,
        unframe,
    )
    from embodiment.identity import resolve_identity  # noqa: F401
    from embodiment.loop import (  # noqa: F401
        BOUNDARY_ACTION,
        BOUNDARY_COMPLETION,
        BOUNDARY_MEMORY,
        CONTROL_BEARING_EVENTS,
        DECISION_ALLOW,
        DECISION_DENY,
        DECISION_OBSERVE,
        DECISION_REWRITE,
        EXIT_BUDGET,
        EXIT_FINISHED,
        EXIT_STOPPED,
        HOOK_EVENTS,
        Boundary,
        CompleteFn,
        ContinuityFn,
        HookDecision,
        HookEvent,
        HookFiring,
        HookFn,
        LoopAborted,
        LoopControls,
        LoopDegradation,
        LoopEvent,
        LoopOutcome,
        ObserverFn,
        OperatorInboxFn,
        ProgressFn,
        ToolError,
        ToolExecutor,
        ToolOutcome,
        UnknownToolError,
        run,
    )
    from embodiment.perception import PerceptionDegradation  # noqa: F401
    from embodiment.perception import perceive  # noqa: F401
    from embodiment.presence import (  # noqa: F401
        ClarifyPolicy,
        UpdateCadence,
        cadence_from_env,
        clarify_from_env,
        is_go_word,
        should_clarify,
        should_update,
    )
    from embodiment.presence_engine import (  # noqa: F401
        DEFAULT_SPEAKER,
        BoundaryContext,
        MuseComment,
        MusePullSeam,
        MuseSeam,
        PresenceEngine,
        PresenceExecutor,
        PresenceIO,
        PresenceSink,
        PresenceTurn,
        build_presence_executor,
    )
    from embodiment.senses_text import (  # noqa: F401
        KNOWLEDGE_ATTRIBUTION,
        SENSES_GROUNDING,
    )
    from embodiment.subagent import (  # noqa: F401
        NO_SPAWNS,
        SPAWN_FAILED,
        SPAWN_GRANTED,
        SPAWN_OUTCOMES,
        SPAWN_REFUSALS,
        SPAWN_REFUSED_ALLOWANCE,
        SPAWN_REFUSED_BUDGET,
        SPAWN_REFUSED_SEAM,
        SpawnRecord,
        SpawnRequest,
        SubagentCall,
        SubagentFn,
        SubagentResult,
    )
