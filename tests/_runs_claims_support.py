"""Shared helpers of the ``test_runs_claims`` parts."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional

from embodiment.decider import DeciderAnswer, DeciderClient
from embodiment.runs import claims as claims_module

C = claims_module


FIXTURE = Path(__file__).parent / "fixtures" / "decider" / "reply-claims.json"


CLAIM = "I started a run to fix the failing tests."


CLEAR = "The run finished an hour ago."


CONVERSATION = "conv-1"


VOICE_TURN = "voice-1"


class Decider:
    """The gateway's decider, faked: one probability for every question, or a code; keeps
    each request body. *gate* blocks every answer until set (a slow decider)."""

    def __init__(
        self,
        probability: float = 0.95,
        code: str = "",
        gate: Optional[threading.Event] = None,
        answer: Optional[DeciderAnswer] = None,
    ) -> None:
        self.probability, self.code, self.gate, self.answer = probability, code, gate, answer
        self.requests: list[dict[str, Any]] = []
        self.domain = "general"

    def ask(self, state: str, questions: dict[str, str]) -> DeciderAnswer:
        self.requests.append(DeciderClient.request_body(state, questions))
        if self.gate is not None:
            self.gate.wait(5.0)
        if self.answer is not None:
            return self.answer
        if self.code:
            return DeciderAnswer(code=self.code, latency_s=0.01)
        return DeciderAnswer(
            probabilities={name: self.probability for name in questions}, latency_s=0.4
        )


class Lane:
    """The runs lane's per-turn record: which turns called a run tool on this thread."""

    def __init__(self, called: tuple[Any, ...] = ()) -> None:
        self.called = set(called)

    def run_tool_called(self, turn: Any) -> bool:
        return turn in self.called


class Host:
    """What the daemon lends the check, recorded."""

    def __init__(
        self, *, live: bool = False, floor: bool = False, write_ok: bool = True, late: bool = False
    ) -> None:
        self.late = late
        self.rows: list[tuple[str, str]] = []
        self.named: list[str] = []
        self.events: list[dict[str, Any]] = []
        self.records: list[tuple[str, str]] = []
        self.said: list[str] = []
        self.is_live, self.floor, self.write_ok = live, floor, write_ok

    def host(self) -> C.ClaimHost:
        return C.ClaimHost(
            write=self.write,
            publish=self.events.append,
            record=lambda code, reason: self.records.append((code, reason)),
            speak=self.said.append,
            live=lambda: self.is_live,
            floor_held=lambda: self.floor,
            busy=lambda: False,
        )

    def write(self, correction: C.Correction) -> Optional[str]:
        if not self.write_ok:
            raise OSError("disk full")
        text = correction.late_text if self.late else correction.text
        self.rows.append((correction.conversation, text))
        self.named.append(correction.corrects)
        return text


def _reply(
    text: str = CLAIM,
    *,
    turn: str = "typed-1",
    language: str = "en",
    spoken: bool = False,
    conversation: str = CONVERSATION,
) -> C.Reply:
    return C.Reply(
        conversation=conversation,
        turn_id=turn,
        text=text,
        language=language,
        spoken=spoken,
        turn_ref=f"ref-{turn}",
    )


def _check(decider: Any = None, host: Optional[Host] = None, **kwargs: Any) -> C.ClaimCheck:
    check = C.ClaimCheck(
        decider if decider is not None else Decider(),
        enabled=kwargs.pop("enabled", True),
        lane_on=kwargs.pop("lane_on", True),
        **kwargs,
    )
    check.bind((host or Host()).host())
    return check


def _drain(check: C.ClaimCheck) -> None:
    while check.waiting():
        check.pump()
