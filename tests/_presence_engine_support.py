"""Shared fakes and helpers of the presence_engine tests (split from test_presence_engine.py)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any, Optional

from embodiment.contract import ContextPacket
from embodiment.presence import UpdateCadence
from embodiment.presence_engine import BoundaryContext, MuseComment, PresenceEngine, PresenceIO

_ENGINE_SRC = Path(__file__).resolve().parents[1] / "embodiment" / "presence_engine.py"


# ── fakes ─────────────────────────────────────────────────────────────────────


class _RecordingIO:
    """A front stand-in: every PresenceIO callback records what it saw."""

    def __init__(
        self,
        pending: Optional[list[str]] = None,
        flight: str = "flight: editing foo.py",
        state: str = "step 3/40",
    ) -> None:
        self.dispatched: list[str] = []
        self.guided: list[str] = []
        self.rendered: list[str] = []
        self.narrated: list[str] = []
        self.reads = 0
        self.polls = 0
        self._pending = list(pending or [])
        self._flight = flight
        self._state = state
        self.narrate_raises = False
        self.render_raises = False
        self.poll_raises = False
        self.guide_raises = False

    # individual callbacks -----------------------------------------------------
    def _read(self) -> str:
        self.reads += 1
        return self._flight

    def _poll(self) -> Optional[str]:
        self.polls += 1
        if self.poll_raises:
            raise RuntimeError("stdin gone")
        return self._pending.pop(0) if self._pending else None

    def _render(self, line: str) -> None:
        if self.render_raises:
            raise RuntimeError("tty gone")
        self.rendered.append(line)

    def _narrate(self, line: str) -> None:
        self.narrated.append(line)
        if self.narrate_raises:
            raise RuntimeError("tts proxy 502")

    def _guide(self, text: str) -> None:
        if self.guide_raises:
            raise RuntimeError("flight plane unwritable")
        self.guided.append(text)

    def io(self) -> PresenceIO:
        return PresenceIO(
            dispatch_to_cortex=self.dispatched.append,
            append_guidance=self._guide,
            read_flight=self._read,
            render=self._render,
            poll_operator_input=self._poll,
            feed_tail=lambda: self._flight,
            task_state=lambda: self._state,
            narrate=self._narrate,
        )


class _FakeMuse:
    """An advisory muse seam stand-in (what task t10 must conform to).

    ``raises`` is either a plain ``bool`` (``True`` raises a generic
    ``RuntimeError`` — the original, still-used shape) or a specific
    ``BaseException`` instance, so fault-injection tests can pin the exact
    exception TYPE a muse endpoint might raise (a dead port, a request error,
    an overflow, lossy JSON) while the engine's degrade-and-record handling
    stays exactly the same either way (t8).
    """

    def __init__(self, comments: Any = None, *, raises: Any = False) -> None:
        self.comments = list(comments or [])
        self.raises = raises
        self.boundaries: list[BoundaryContext] = []

    def __call__(self, boundary: BoundaryContext) -> Optional[MuseComment]:
        self.boundaries.append(boundary)
        if self.raises:
            if isinstance(self.raises, BaseException):
                raise self.raises
            raise RuntimeError("muse endpoint refused connection")
        if not self.comments:
            return None
        return self.comments.pop(0)


class _DrainMuse:
    """A DRAIN-shaped muse stand-in — the seam task t10b's runner implements.

    ``consider`` starts thinking somewhere else and returns immediately;
    ``drain`` hands back whatever is ready *now* (an empty drain is normal);
    ``degradation`` reports the lane having stopped for good, WITHOUT raising.
    """

    def __init__(
        self,
        ready: Any = None,
        *,
        consider_raises: Any = False,
        drain_raises: Any = False,
        degradation: Any = None,
        degradation_raises: bool = False,
    ) -> None:
        self.ready = list(ready or [])
        self.considered: list[BoundaryContext] = []
        self.drained_at: list[int] = []
        self.consider_raises = consider_raises
        self.drain_raises = drain_raises
        self._degradation = degradation
        self.degradation_raises = degradation_raises

    def consider(self, boundary: BoundaryContext) -> None:
        self.considered.append(boundary)
        if self.consider_raises:
            raise self.consider_raises

    def drain(self, *, step_count: int = 0) -> list[MuseComment]:
        self.drained_at.append(step_count)
        if self.drain_raises:
            raise self.drain_raises
        ready, self.ready = self.ready, []
        return ready

    def degradation(self) -> Optional[str]:
        if self.degradation_raises:
            raise RuntimeError("the seam's own health probe exploded")
        return self._degradation


def _engine(
    io: Optional[_RecordingIO] = None,
    *,
    muse: Any = None,
    cadence: Optional[UpdateCadence] = None,
    clock: Any = None,
    enabled: bool = True,
    speaker: Optional[str] = None,
    history_provider: Any = None,
) -> tuple[PresenceEngine, _RecordingIO]:
    io = io if io is not None else _RecordingIO()
    kwargs: dict[str, Any] = {}
    if speaker is not None:
        kwargs["speaker"] = speaker
    engine = PresenceEngine(
        io=io.io(),
        muse=muse,
        cadence=cadence,
        clock=clock,
        enabled=enabled,
        history_provider=history_provider,
        **kwargs,
    )
    return engine, io


# ── 3b. fault-injection hardening across every public entry point (t8) ────────

#: The four fault classes named in the build brief (C3): a dead port, a
#: request error, a context/window overflow, and lossy/malformed JSON. A real
#: muse seam is a network call (t10's contract) and any of these is a
#: plausible exception it raises; the engine's existing generic
#: ``except Exception`` in ``_muse_turns_for`` already degrades every one of
#: them identically — these tests PROVE that across the three public
#: PresenceSink entry points, pinning the exact exception type rather than a
#: generic RuntimeError stand-in.
_FAULT_CLASSES = [
    ConnectionRefusedError("dead port: connection refused"),
    TimeoutError("request error: timed out"),
    OverflowError("overflow: context window exceeded"),
    json.JSONDecodeError("lossy JSON", "doc", 0),
]


_FAULT_IDS = ["dead-port", "request-error", "overflow", "lossy-json"]


# ── 8. AST guards + the loop-only boundary ────────────────────────────────────


def _imported_modules() -> set[str]:
    tree = ast.parse(_ENGINE_SRC.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


# ── 10. the terminal boundary: drain without consider (issue #17, t4) ─────────


class _ThreeBeatSink:
    """A sink written against the THREE-beat protocol, with no terminal beat.

    The compatibility case: every sink that exists today has exactly this shape,
    so the loop must keep driving it exactly as it does now.
    """

    def __init__(self) -> None:
        self.boundaries: list[tuple[int, bool]] = []

    @property
    def active(self) -> bool:
        return True

    def acknowledge(self, packet: Optional[ContextPacket]) -> list[Any]:
        return []

    def on_operator_message(self, text: str) -> list[Any]:
        return []

    def on_progress_boundary(self, *, step_count: int = 0, phase_changed: bool = False):
        self.boundaries.append((step_count, phase_changed))
        return []


class _LaggingMuse:
    """A muse whose counsel is ready one drain AFTER the boundary that prompted it.

    That single beat of lag is the whole of issue #17. Every ordinary boundary
    gets its counsel back at the next beat; the LAST boundary considered has no
    next beat, so before this fix its counsel had nowhere to arrive and was
    dropped ``muse-insight-late`` at close — measured once per run, 4 of 4.
    """

    def __init__(self) -> None:
        self.considered: list[BoundaryContext] = []
        self.drained_at: list[int] = []
        self._in_flight: list[MuseComment] = []
        self._ready: list[MuseComment] = []

    def consider(self, boundary: BoundaryContext) -> None:
        self.considered.append(boundary)
        self._in_flight.append(
            MuseComment(guidance=f"counsel on {boundary.kind}@{boundary.step_count}")
        )

    def drain(self, *, step_count: int = 0) -> list[MuseComment]:
        self.drained_at.append(step_count)
        ready, self._ready = self._ready, self._in_flight
        self._in_flight = []
        return ready

    def degradation(self) -> Optional[str]:
        return None
