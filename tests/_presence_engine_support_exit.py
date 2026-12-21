"""Shared fakes and helpers of the presence_engine tests (split from test_presence_engine.py)."""

from __future__ import annotations

from typing import Any, Optional

from embodiment.contract import ContextPacket, ModelResponse, Task, ToolCall
from embodiment.loop import EXIT_FINISHED, EXIT_STOPPED, LoopControls, ToolOutcome, run
from embodiment.presence import UpdateCadence
from embodiment.presence_engine import BOUNDARY_SYNTHESIS, MuseComment, PresenceEngine, PresenceIO
from tests._presence_engine_support import _LaggingMuse


class _SynthesisHost:
    """A host driving the REAL loop into its forced final synthesis turn.

    The scripted model never calls ``finish``, so the drive spends its whole
    reading budget, exits on budget with no summary, and ``run`` fires the ONE
    synthesis turn it reserved. That turn's phase notice is the terminal
    boundary — the last moment counsel can still change the output.

    ``append_guidance`` appends the advisory text to the LIVE message list the
    loop hands ``complete`` (``complete`` is handed ``ctx.messages`` itself), so
    a test can read exactly what the synthesis turn saw.
    """

    def __init__(self) -> None:
        self.executed: list[str] = []
        self.guided: list[str] = []
        self.rendered: list[str] = []
        self.messages_at_turn: list[list[dict[str, Any]]] = []
        self._live: Optional[list[dict[str, Any]]] = None

    # the model seam ----------------------------------------------------------
    def complete(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self._live = messages
        self.messages_at_turn.append([dict(m) for m in messages])
        turn = len(self.messages_at_turn)
        return ModelResponse(
            tool_calls=[ToolCall(id=f"c{turn}", name="read_file", arguments={"path": "a.py"})]
        )

    # the tool surface --------------------------------------------------------
    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.executed.append(name)
        return ToolOutcome(result=f"{name} ok")

    # the presence IO ---------------------------------------------------------
    def _guide(self, text: str) -> None:
        self.guided.append(text)
        if self._live is not None:
            self._live.append({"role": "user", "content": text})

    def io(self) -> PresenceIO:
        return PresenceIO(
            append_guidance=self._guide,
            render=self.rendered.append,
            task_state=lambda: f"step {len(self.executed)}",
        )

    def drive(self, presence: Any, *, max_steps: int = 2) -> Any:
        return run(
            self.complete,
            Task(
                id="t4",
                repo_path="/repo",
                instruction="do the thing",
                context_packet=ContextPacket(original="do the thing", ack="on it"),
            ),
            executor=self,
            max_steps=max_steps,
            presence=presence,
        )

    def synthesis_turn(self) -> list[dict[str, Any]]:
        """The messages the LAST completion — the synthesis turn — was handed."""
        return self.messages_at_turn[-1]


# ── 11. the terminal beat fires at DRIVE END, on every exit (issue #23, t25) ──


class _ExitHost:
    """A host that drives the REAL loop to a CHOSEN exit reason.

    ``_SynthesisHost`` above can only produce one exit: its scripted model never
    finishes, so the drive always ends on budget. That is exactly why issue #23
    went unnoticed — the terminal beat rode the forced-synthesis phase notice,
    and the only exit ever exercised end-to-end was the one that forces
    synthesis. ``_maybe_force_synthesis`` returns early on a clean finish with a
    summary, so a ``finish`` drive fired **zero** terminal beats, and the
    measured baseline (one late drop per run, 4 of 4) came from clean finishes.

    This host takes the exit as a parameter so all three can be asserted:

    * ``EXIT_FINISHED`` — the second turn calls ``finish`` with a summary, so no
      synthesis turn happens at all and there is no later completion of any kind.
    * ``EXIT_STOPPED`` — the second turn is bare prose with nudges disabled.
    * ``EXIT_BUDGET`` — every turn calls a tool until the reading budget is gone.

    ``append_guidance`` appends to the LIVE message list the loop hands
    ``complete`` (the same wiring ``_SynthesisHost`` uses, and the one
    ``examples/proof.py`` now ships), and every call the drive makes is stamped
    into ``order`` so the *placement* of the terminal beat — not merely its
    existence — can be asserted.
    """

    SUMMARY = "S(n) = (n+1)! - 1"

    def __init__(self, exit_reason: str) -> None:
        self._exit = exit_reason
        self.executed: list[str] = []
        self.guided: list[str] = []
        self.rendered: list[str] = []
        self.order: list[str] = []
        self.messages_at_turn: list[list[dict[str, Any]]] = []
        self.live: Optional[list[dict[str, Any]]] = None

    # the model seam ----------------------------------------------------------
    def complete(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.live = messages
        self.messages_at_turn.append([dict(m) for m in messages])
        turn = len(self.messages_at_turn)
        self.order.append("complete")
        if turn >= 2 and self._exit == EXIT_FINISHED:
            return ModelResponse(tool_calls=[ToolCall(id=f"c{turn}", name="finish", arguments={})])
        if turn >= 2 and self._exit == EXIT_STOPPED:
            return ModelResponse(content="that is about as far as I got")
        return ModelResponse(
            tool_calls=[ToolCall(id=f"c{turn}", name="read_file", arguments={"path": "a.py"})]
        )

    # the tool surface --------------------------------------------------------
    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.executed.append(name)
        if name == "finish":
            return ToolOutcome(result="done", finished=True, finish_summary=self.SUMMARY)
        return ToolOutcome(result=f"{name} ok")

    # the presence IO ---------------------------------------------------------
    def _guide(self, text: str) -> None:
        self.guided.append(text)
        if self.live is not None:
            self.live.append({"role": "user", "content": text})

    def io(self) -> PresenceIO:
        return PresenceIO(
            append_guidance=self._guide,
            render=self.rendered.append,
            task_state=lambda: f"step {len(self.executed)}",
        )

    def drive(self, presence: Any, *, max_steps: int = 3) -> Any:
        return run(
            self.complete,
            Task(
                id="t25",
                repo_path="/repo",
                instruction="do the thing",
                context_packet=ContextPacket(original="do the thing", ack="on it"),
            ),
            executor=self,
            max_steps=max_steps,
            presence=presence,
            controls=LoopControls(max_continue_nudges=0),
            continuity=lambda point: self.order.append(point.name),
        )

    # what the assertions read ------------------------------------------------
    def last_turn(self) -> list[dict[str, str]]:
        return self.messages_at_turn[-1]


class _OrderedLaggingMuse(_LaggingMuse):
    """A lagging muse that stamps every drain into the host's call order."""

    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self._order = order

    def drain(self, *, step_count: int = 0) -> list[MuseComment]:
        self._order.append("drain")
        return super().drain(step_count=step_count)


def _drive_to(exit_reason: str) -> tuple[_ExitHost, _LaggingMuse, PresenceEngine, Any]:
    """Drive one real loop to *exit_reason* with a lagging muse attached."""
    host = _ExitHost(exit_reason)
    muse = _OrderedLaggingMuse(host.order)
    engine = PresenceEngine(io=host.io(), muse=muse, cadence=UpdateCadence(every_steps=1))
    outcome = host.drive(engine)
    assert outcome.exit_reason == exit_reason  # the fixture drove what it claimed
    return host, muse, engine, outcome


def _terminal_drains(engine: PresenceEngine) -> int:
    return [r.point for r in engine.records].count(f"muse:{BOUNDARY_SYNTHESIS}")
