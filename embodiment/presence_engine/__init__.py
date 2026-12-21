"""The presence pump — ONE loop-internal engine every surface shares (task t7).

An interactive session, an attached talk lane, a background run's progress sink
and a mesh resident all drive the SAME beats — acknowledge, relay, proactive
update — through this engine, so "talking to one embodied agent" feels identical
on every front. It assumes **no TTY, no thread and no clock**: all IO rides the
injected :class:`PresenceIO` callbacks, and the update cadence is step/phase
based (:mod:`embodiment.presence`), never timer-based.

A REDESIGN, not a port
----------------------
This module is descended from colleague ``1.52.1``'s ``presence_engine.py``, but
it is **not** an extraction of it. Upstream, every boundary was handed to a
``SensesLoopDriver`` — the senses *coordination* loop, a second agentic loop that
answered each boundary with a tools-off JSON "move". embodiment ships exactly ONE
loop (the bounded tool loop; ``senses_loop.py`` stays in colleague), so the
driver seam had to be rebuilt around the pair embodiment actually ships:

* **cortex** — the worker that owns the bounded tool loop, performs repo actions
  and final synthesis, and holds **final authority**. The engine reaches it only
  through the acting callbacks on :class:`PresenceExecutor`
  (``dispatch_to_cortex`` / ``guide_cortex`` / ``read_flight``) and is called
  *by* it at each progress boundary (:class:`PresenceSink`).
* **muse** — an OPTIONAL advisory subconsciousness that comments on a boundary.
  It **proposes, never decides**: its narration is rendered to the operator and
  its guidance is appended to the running loop as plain advisory text. There is
  no path from a muse comment to a tool-call decision, because the acting
  surface has no deny/rewrite field to bind.

Why the muse seam is a DRAIN (task t10b, deviation d1)
------------------------------------------------------
t7's seam was a synchronous pull — one call per boundary, one comment back.
Deviation ``d1`` made the muse a *parallel* thinking loop running on its own
thread (:mod:`embodiment.muse_runner`), so an insight is almost never ready at
the boundary that prompted it. :class:`MuseSeam` is therefore two non-blocking
calls, plus a health probe:

* ``consider(boundary)`` — offer the boundary; the seam thinks about it wherever
  and whenever it likes. The pump does not wait, and gets nothing back.
* ``drain(step_count=…)`` — collect whatever finished in the meantime. **An
  empty drain is the normal case**, not a fault. ``step_count`` is the actor
  loop's current step, so a seam can judge its own insights' staleness.
* ``degradation()`` — ``None`` while the lane is healthy; a short reason once it
  has stopped thinking for good. A seam that reports one is unbound exactly like
  a seam that raises, with the same single operator-facing notice.

There is one beat where that pairing comes apart. The **terminal** boundary
(:meth:`PresenceEngine.on_terminal_boundary`, fired once at drive end — on
every exit reason, before any forced final synthesis turn) drains and never
considers: the actor reaches no further boundary after it, so a session started
there is guaranteed to be still compiling when the runner closes — the measured
loss issue #17 names. It is the one beat whose job is delivery rather than
presence.

t7's callable is still accepted as :class:`MusePullSeam` and adapted internally,
so hosts (and :class:`embodiment.muse.MuseLoop`) that want one synchronous
thinking session per boundary keep working unchanged. **The thread lives in the
runner, never here**: this module still imports no ``threading``, no ``time``
and no ``asyncio``, and an AST test pins that.

Because a muse notice *comments on* a beat, a degradation is latched during the
beat and its notice is rendered **after** the beat's own turns land — never
ahead of the thing it is commenting on.

The **museless run is the default, primary path**, not a degraded exception: with
no muse configured the engine still acknowledges (from the intake packet's own
``ack``) and still narrates progress (from the loop's own state), spending zero
model calls. A muse that is configured and then fails degrades to that same
cortex-only lane — but *visibly*: the failed invocation, the transition, its
reason and a rendered notice all land where the host can see them.

Three lanes, one ladder — ``muse`` → ``cortex-only`` → ``off``. Only a
*transition* into ``cortex-only`` is a degradation; *starting* there is normal.

Why there is no ``import time`` here
------------------------------------
Upstream's docstring claimed "no TTY, no thread, no clock" while the module
imported ``time`` and stamped ``time.time()`` onto its capped-update record. The
contract loses either way: an engine that reads a clock is not clock-free, and a
record with no timestamp at all is less useful to a host folding it into an
artifact beside timestamped entries. This module resolves it by **injection**:
the optional ``clock`` constructor argument is the only source of a timestamp,
and its default (``None``) means the ``at`` key is **omitted entirely** rather
than fabricated as a zero. A fabricated timestamp would be exactly the silent
dishonesty constraint C3 forbids; an absent one is legible. An AST test pins
that ``time`` / ``threading`` / ``datetime`` / ``subprocess`` are never imported
here.

What this engine is NOT
-----------------------
It is not a presence *event stream*. There is no ``subscribe``, no ``emit``, no
listener registry: presence stays loop-internal, and expression surfaces
(``reterminal``, ``harmonics-cli``) are explicitly not consumers. :meth:`
PresenceEngine.snapshot` is a **pull-only** fold of what already happened,
shaped like the contract's ``SensesBlock`` fields so a host records it without
inventing a schema.

The engine imports NO front module (CLI / explain / ``__main__``) — fronts depend
on it, never the reverse, pinned by an import-graph test.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.contract import ContextPacket, SensesRecord
from embodiment.presence import UpdateCadence
from embodiment.presence_engine.beats import _PresenceBeats
from embodiment.presence_engine.constants import (
    BOUNDARY_CADENCE_TICK,
    BOUNDARY_INTAKE,
    BOUNDARY_OPERATOR_INPUT,
    BOUNDARY_SYNTHESIS,
    DEFAULT_SPEAKER,
    MODE_CORTEX_ONLY,
    MODE_MUSE,
    MODE_OFF,
    SOURCE_CORTEX,
    SOURCE_MUSE,
    SOURCE_OPERATOR,
    SOURCE_PACKET,
    TURN_ACK,
    TURN_RELAY,
    TURN_UPDATE,
)
from embodiment.presence_engine.muse import _PresenceMuse
from embodiment.presence_engine.output import _PresenceOutput
from embodiment.presence_engine.shapes import (
    BoundaryContext,
    MuseComment,
    MusePullSeam,
    MuseSeam,
    PresenceExecutor,
    PresenceIO,
    PresenceSink,
    PresenceTurn,
    _as_drain_seam,
    build_presence_executor,
)

__all__ = [
    "BOUNDARY_INTAKE",
    "BOUNDARY_OPERATOR_INPUT",
    "BOUNDARY_CADENCE_TICK",
    "BOUNDARY_SYNTHESIS",
    "DEFAULT_SPEAKER",
    "TURN_ACK",
    "TURN_UPDATE",
    "TURN_RELAY",
    "MODE_MUSE",
    "MODE_CORTEX_ONLY",
    "MODE_OFF",
    "SOURCE_PACKET",
    "SOURCE_OPERATOR",
    "SOURCE_MUSE",
    "SOURCE_CORTEX",
    "BoundaryContext",
    "MuseComment",
    "MusePullSeam",
    "MuseSeam",
    "PresenceEngine",
    "PresenceExecutor",
    "PresenceIO",
    "PresenceSink",
    "PresenceTurn",
    "build_presence_executor",
]


# ── the injected IO surface ───────────────────────────────────────────────────


# ── the shapes the seams exchange ─────────────────────────────────────────────


# ── the pump ──────────────────────────────────────────────────────────────────


class PresenceEngine(_PresenceBeats, _PresenceMuse, _PresenceOutput):
    """Drive the presence beats for one work item, front-agnostically.

    Args:
        io: the injected IO surface; a fully defaulted :class:`PresenceIO`
            (every callback a no-op) when omitted.
        executor: the acting surface; built from ``io`` when omitted.
        cadence: step/phase update cadence; :class:`UpdateCadence` defaults when
            omitted.
        muse: the OPTIONAL advisory seam — either the drain-shaped
            :class:`MuseSeam` (the primary shape) or t7's :class:`MusePullSeam`
            callable, which is adapted onto it. ``None`` — the default — is the
            primary tested path, not a degraded one, and costs no thread
            anywhere in the stack.
        history_provider: optional rolling-history callable threaded into every
            boundary. A provider that raises is recorded once and then left
            alone, never retried and never fatal.
        clock: the ONLY source of a wall-clock timestamp. ``None`` (the default)
            means recorded entries carry no ``at`` key at all.
        enabled: ``False`` disarms the lane entirely — every beat is a strict
            no-op and nothing is recorded.
        speaker: label prefixed onto operator-facing lines.
    """

    def __init__(
        self,
        *,
        io: Optional[PresenceIO] = None,
        executor: Optional[PresenceExecutor] = None,
        cadence: Optional[UpdateCadence] = None,
        muse: Optional[Any] = None,
        history_provider: Optional[Callable[[], Optional[list[dict[str, str]]]]] = None,
        clock: Optional[Callable[[], float]] = None,
        enabled: bool = True,
        speaker: str = DEFAULT_SPEAKER,
    ) -> None:
        self._io = io if io is not None else PresenceIO()
        self._executor = executor if executor is not None else build_presence_executor(self._io)
        self._cadence = cadence if cadence is not None else UpdateCadence()
        self._muse = _as_drain_seam(muse)
        self._history_provider = history_provider
        self._clock = clock
        self._enabled = bool(enabled)
        self._speaker = speaker or DEFAULT_SPEAKER

        self._packet: Optional[ContextPacket] = None
        # Cadence bookkeeping — step/phase based, never a clock.
        self._last_update_step = 0
        self._updates_sent = 0
        self._capped_recorded = False
        self._muse_degraded = False
        #: A latched muse degradation, rendered after the beat it commented on.
        self._pending_degradation: Optional[tuple[str, str]] = None
        # The ledger, shaped like the contract's SensesBlock fields.
        self._records: list[SensesRecord] = []
        self._chat: list[dict[str, Any]] = []
        self._injections: list[dict[str, Any]] = []

    # ── state ────────────────────────────────────────────────────────────────
    @property
    def active(self) -> bool:
        """True iff the presence lane is armed (not the ``off`` mode)."""
        return self._enabled

    @property
    def mode(self) -> str:
        """The current lane: ``off``, ``muse``, or ``cortex-only``."""
        if not self._enabled:
            return MODE_OFF
        return MODE_MUSE if self._muse is not None else MODE_CORTEX_ONLY

    @property
    def muse_degraded(self) -> bool:
        """True iff cortex-only was REACHED by a muse failure, not configured."""
        return self._muse_degraded

    @property
    def records(self) -> list[SensesRecord]:
        return list(self._records)

    # ── artifact ─────────────────────────────────────────────────────────────
    def snapshot(self) -> dict[str, Any]:
        """A PULL-ONLY fold of what already happened — never a live stream.

        Shaped like the contract's ``SensesBlock`` fields (``records`` / ``chat``
        / ``injections``) so a host records presence without inventing a schema.
        Returns copies: a caller cannot mutate the engine's ledger through it.
        """
        return {
            "records": list(self._records),
            "chat": [dict(entry) for entry in self._chat],
            "injections": [dict(entry) for entry in self._injections],
        }

    def _narrate(self, text: str) -> None:
        """Best-effort narration — the ONE callback whose exceptions are swallowed.

        Runs strictly after ``render`` and is deliberately over-defensive: a
        failed or absent synthesis can never alter the text path it narrates, so
        an unwired or broken voice hook leaves every rendered line identical.
        """
        try:
            self._io.narrate(text)
        except Exception:  # nosec B110 # noqa: BLE001  # voice must never disturb text
            pass
