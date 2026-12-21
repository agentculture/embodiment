"""The presence engine's IO surface, shapes and seams (moved from `presence_engine`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from embodiment.contract import ContextPacket
from embodiment.presence_engine.constants import _last_line


def _noop_dispatch(_instruction: str) -> None:
    return None


def _noop_guidance(_text: str) -> None:
    return None


def _noop_read_flight() -> Any:
    return ""


def _noop_render(_line: str) -> None:
    return None


def _noop_poll() -> Optional[str]:
    return None


def _noop_feed_tail() -> Any:
    return ""


def _noop_task_state() -> Any:
    return None


def _noop_narrate(_line: str) -> None:
    return None


@dataclass
class PresenceIO:
    """The injected IO surface a host supplies — eight plain callables.

    No TTY, thread, socket or clock is implied by any of them, and every one is
    defaulted to a no-op, so a host wires only what it actually has and an
    unarmed surface stays a strict no-op.

    - ``dispatch_to_cortex(instruction)`` — hand a work instruction to the cortex
      loop. The engine passes the operator's **verbatim** words, never a model's
      reading of them. A host that starts the loop itself leaves this unset.
    - ``append_guidance(text)`` — append advisory text to the running loop (the
      one channel both an operator relay and a muse comment travel down).
    - ``read_flight()`` — the run's current status/feed, read once per *driven*
      boundary (never per step).
    - ``render(line)`` — display one presence line to the operator. A failure
      here is the host's to see: it is NOT swallowed.
    - ``poll_operator_input()`` — pending operator text (non-blocking), else
      ``None``.
    - ``feed_tail()`` — the recent feed tail used to ground a boundary.
    - ``task_state()`` — a short run snapshot (step / phase / last tool); the
      preferred source for a museless progress line.
    - ``narrate(line)`` — OPTIONAL text-to-speech narration of a rendered line.
      This is the ONE callback whose exceptions the engine swallows: a failed or
      absent synthesis must never disturb the text path it narrates. Everything
      else fails loudly, because a presence layer that hides its own breakage is
      worse than none.
    """

    dispatch_to_cortex: Callable[[str], Any] = _noop_dispatch
    append_guidance: Callable[[str], Any] = _noop_guidance
    read_flight: Callable[[], Any] = _noop_read_flight
    render: Callable[[str], None] = _noop_render
    poll_operator_input: Callable[[], Optional[str]] = _noop_poll
    feed_tail: Callable[[], Any] = _noop_feed_tail
    task_state: Callable[[], Any] = _noop_task_state
    narrate: Callable[[str], None] = _noop_narrate


@dataclass
class PresenceExecutor:
    """The ACTING surface: the three callbacks that touch the running loop.

    Separated from :class:`PresenceIO` (the *presence* surface: render, poll,
    narrate, and the two read-only state taps) so a host can wrap what the pump
    is allowed to DO — e.g. gate ``guide_cortex`` behind its own policy —
    without rebuilding its IO.

    There is deliberately no ``deny`` / ``rewrite`` / ``pre_tool`` field. The
    muse proposes and never decides, and that boundary is held by the
    *mechanism*: no muse-sourced value can reach a tool-call decision, because
    the engine has no callback through which it could.

    Upstream's executor also carried ``reply_to_operator`` and ``clarify``; both
    were no-ops there (the engine renders operator-facing text itself) and they
    named moves in a coordination-loop vocabulary that does not ship here, so
    they are dropped rather than kept as dead seams.
    """

    dispatch_to_cortex: Callable[[str], Any] = _noop_dispatch
    guide_cortex: Callable[[str], Any] = _noop_guidance
    read_flight: Callable[[], Any] = _noop_read_flight


def build_presence_executor(io: PresenceIO) -> PresenceExecutor:
    """Bind the acting callbacks to *io*.

    The engine builds one of these from its ``io`` when no executor is injected,
    so the common case stays a single wiring step.
    """
    return PresenceExecutor(
        dispatch_to_cortex=io.dispatch_to_cortex,
        guide_cortex=io.append_guidance,
        read_flight=io.read_flight,
    )


@dataclass(frozen=True)
class BoundaryContext:
    """Everything the pump knows at one boundary — the muse's whole input.

    Frozen: an advisory seam reads the boundary, it never edits the run.
    """

    kind: str
    operator_input: Optional[str] = None
    packet: Optional[ContextPacket] = None
    feed_tail: Any = ""
    task_state: Any = None
    flight: Any = ""
    step_count: int = 0
    phase_changed: bool = False
    reason: str = ""
    history: Optional[list[dict[str, str]]] = None


@dataclass
class MuseComment:
    """What an advisory muse may return for one boundary — all of it optional.

    ``text`` is narration for the operator; ``guidance`` is advisory text
    appended to the running loop for the cortex to read and weigh. ``tokens``
    and ``latency`` are the seam's OWN measurements — the engine has no clock and
    never estimates them; absent, they stay ``None`` in the record rather than
    becoming a fabricated zero.
    """

    text: str = ""
    guidance: str = ""
    tokens: Optional[int] = None
    latency: Optional[float] = None


@dataclass
class PresenceTurn:
    """One beat's outcome: what was said, what was injected, and by whom.

    ``chat_entry`` / ``injection`` mirror the contract's ``SensesBlock`` entry
    shapes so a host folds them without a parallel schema; ``source`` names the
    role that actually contributed the text.
    """

    kind: str
    source: str
    chat_entry: Optional[dict[str, Any]] = None
    injection: Optional[dict[str, Any]] = None


@runtime_checkable
class MuseSeam(Protocol):
    """The optional advisory seam — a DRAIN, not a synchronous pull (task t10b).

    Three non-blocking calls. None of them may block the pump, because the pump
    runs inside the actor loop and the actor loop must never wait on a second
    mind:

    * ``consider(boundary)`` — offer one :class:`BoundaryContext` to think
      about. Returns nothing; whether, where and for how long the seam thinks is
      entirely its own business.
    * ``drain(step_count=…)`` — return whatever advisory comments are ready
      *now*, oldest first. **An empty list is the normal case.** ``step_count``
      is the actor loop's current step, handed over so a seam can judge whether
      its own insights have gone stale (see :func:`embodiment.muse.is_stale`).
    * ``degradation()`` — ``None`` while the lane is healthy; a short,
      operator-readable reason once it has stopped thinking for good. It is a
      METHOD rather than a property so this protocol stays callable-members-only
      and therefore usable with both ``isinstance`` and ``issubclass``.

    The seam receives no acting callbacks and returns no decision, only text.
    Any of the three may raise — the engine degrades and records rather than
    propagating — and it owns its own timing and configuration (an endpoint
    arrives through the host's explicit configuration when the seam is built,
    resolved BY ROLE NAME and never inferred from a model name by this module).

    One OPTIONAL fourth capability
    ------------------------------
    ``drain_terminal(step_count=…)`` — the same drain, told that no further
    beat is coming. :meth:`PresenceEngine.on_terminal_boundary` probes for it by
    name and falls back to ``drain``, so it is deliberately **not** a member of
    this protocol: three members remain the whole contract and a seam without
    it behaves byte-identically. A seam that has it (as
    :class:`embodiment.muse_runner.ThreadedMuseRunner` does) can record what its
    final delivery was — the one fact about its own lifecycle a seam cannot
    observe, because only the driving loop knows where the drive ends.
    """

    def consider(self, boundary: BoundaryContext) -> None: ...

    def drain(self, *, step_count: int = 0) -> list[MuseComment]: ...

    def degradation(self) -> Optional[str]: ...


@runtime_checkable
class MusePullSeam(Protocol):
    """t7's synchronous seam: one call per boundary, one comment back.

    Still accepted by :class:`PresenceEngine` and adapted onto
    :class:`MuseSeam` internally, so a host that wants one thinking session per
    boundary — on the caller's own thread, with no concurrency anywhere — keeps
    working unchanged. :class:`embodiment.muse.MuseLoop` satisfies exactly this,
    which is what let the pump move to the drain shape without a flag day.
    """

    def __call__(self, boundary: BoundaryContext) -> Optional[MuseComment]: ...


class _PullSeam:
    """Adapt a :class:`MusePullSeam` onto the drain shape.

    The pull happens inside ``consider`` — the same call, at the same boundary,
    with the same exceptions — and the comment is handed straight back by the
    ``drain`` that follows it in the same beat. So an adapted seam behaves
    exactly as it did under t7, and the engine has ONE code path.
    """

    def __init__(self, pull: Any) -> None:
        self._pull = pull
        self._ready: list[MuseComment] = []

    def consider(self, boundary: BoundaryContext) -> None:
        comment = self._pull(boundary)
        if comment is not None:
            self._ready.append(comment)

    def drain(self, *, step_count: int = 0) -> list[MuseComment]:
        ready, self._ready = self._ready, []
        return ready

    def degradation(self) -> Optional[str]:
        """Never self-reports: a pull seam signals failure by raising."""
        return None


def _as_drain_seam(muse: Any) -> Any:
    """Normalize either accepted muse shape to the drain shape. Never raises."""
    if muse is None:
        return None
    if hasattr(muse, "consider") and hasattr(muse, "drain"):
        return muse
    return _PullSeam(muse)


def _collect(muse: Any, *, step_count: int, terminal: bool) -> Any:
    """Collect what is ready, telling the seam when this drain is the LAST one.

    ``drain_terminal`` is an OPTIONAL capability, probed for by name exactly as
    :func:`embodiment.loop._presence_terminal` probes this engine for
    ``on_terminal_boundary``. :class:`MuseSeam` still declares three members and
    a seam without the verb is drained exactly as before, byte for byte — so no
    seam a host already wrote changes shape.

    A seam that HAS it is told the one thing it cannot observe for itself: that
    no further beat is coming. That is what lets it record what its final
    delivery actually was — the beat whose job is delivery rather than presence
    is the one whose outcome a host must be able to check (constraint C3), and
    a fix to delivery that makes delivery unobservable is not a fix.
    """
    if terminal:
        drain_terminal = getattr(muse, "drain_terminal", None)
        if callable(drain_terminal):
            return drain_terminal(step_count=step_count)
    return muse.drain(step_count=step_count)


@runtime_checkable
class PresenceSink(Protocol):
    """What a driving loop calls — the contract task t4's bounded loop binds to.

    A loop takes an optional sink, calls :meth:`acknowledge` once before its
    first step, :meth:`on_progress_boundary` once per step, and routes any
    operator message through :meth:`on_operator_message`. With no sink (or an
    inactive one) the loop is byte-identical to a loop with no presence at all.

    These three beats are the whole REQUIRED protocol. There is a fourth,
    OPTIONAL one — ``on_terminal_boundary(step_count=…)``, the beat at drive end
    (:meth:`PresenceEngine.on_terminal_boundary`) — which
    the loop *probes for* rather than requires, exactly as
    ``embodiment.lifecycle.ContinuityLifecycle._gather_compiled_from`` probes a
    muse for its citation surface. It is deliberately NOT declared
    here: a sink written against these three beats is still a ``PresenceSink``
    and still drives identically, and adding a fourth required member would
    make every such sink fail ``isinstance`` overnight.
    """

    @property
    def active(self) -> bool: ...

    def acknowledge(self, packet: Optional[ContextPacket]) -> list[PresenceTurn]: ...

    def on_operator_message(self, text: str) -> list[PresenceTurn]: ...

    def on_progress_boundary(
        self, *, step_count: int = 0, phase_changed: bool = False
    ) -> list[PresenceTurn]: ...


def _structural_update(boundary: BoundaryContext) -> str:
    """A progress line built from the loop's OWN state — no model, no invention.

    This is what keeps the museless run genuinely present: the text is derived
    from what the run actually reports (state, then flight, then feed tail), so
    it can be stale but never fabricated. Nothing to report means nothing is
    said.
    """
    for value in (boundary.task_state, boundary.flight, boundary.feed_tail):
        line = _last_line(value)
        if line:
            return f"still working — {line}"
    return ""
