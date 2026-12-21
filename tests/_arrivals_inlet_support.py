"""Shared helpers for the ``test_arrivals_inlet`` parts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st

OUTCOME = "outcome"

CONV_ID = "conversation_id"

LEVEL = "level"

SRC = "source"

RUN_1 = "run_1"

K_ACCEPTED = "accepted"

K_CAPPED = "capped"

K_REFUSED = "refused"

K_STALE = "stale"

FINISHED = "finished"

HTTP_STATUS = "http_status"

NOW = 1_800_000_000.0

EXISTING = "conv-existing"

SOURCE = "workflow-nightly"

TEXT = "the nightly workflow finished"

#: The store's key of the relayed event "e1", the id every send uses unless told.
E1 = st.relay_key("e1")


class Host:
    """What the daemon lends the inlet, recording every call."""

    def __init__(self, existing: tuple[str, ...] = (EXISTING,), opens: bool = True) -> None:
        self.existing = set(existing)
        self.opens = opens
        self.opened: list[tuple[str, str, str]] = []
        #: Conversations the operator opened for events (their own first row).
        self.opened_for_events: list[str] = []
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.recorded: list[tuple[str, str]] = []
        #: The live conversation's id, or None when the daemon has none.
        self.live: Optional[str] = None
        #: Conversations another agent holds over the mesh.
        self.agents: set[str] = set()

    def agent_conversation(self, conversation_id: str) -> bool:
        return conversation_id in self.agents

    def live_conversation(self) -> Optional[str]:
        return self.live

    def conversation_exists(self, conversation_id: str) -> bool:
        return conversation_id in self.existing

    def open_conversation(self, conversation_id: str, source: str, kind: str) -> bool:
        self.opened.append((conversation_id, source, kind))
        if self.opens:
            self.existing.add(conversation_id)
        return self.opens

    def open_for_events(self, conversation_id: str) -> bool:
        self.opened_for_events.append(conversation_id)
        if self.opens:
            self.existing.add(conversation_id)
        return self.opens

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        self.published.append((kind, data))

    def record(self, code: str, reason: str) -> None:
        self.recorded.append((code, reason))

    def hooks(self) -> il.InletHost:
        return il.InletHost(
            conversation_exists=self.conversation_exists,
            open_conversation=self.open_conversation,
            publish=self.publish,
            record=self.record,
            open_for_events=self.open_for_events,
            live_conversation=self.live_conversation,
            agent_conversation=self.agent_conversation,
        )


class Clock:
    def __init__(self) -> None:
        self.wall = NOW
        self.mono = 1000.0

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class Rig:
    def __init__(self, tmp_path: Path, host: Optional[Host] = None, **kw: Any) -> None:
        self.clock = Clock()
        self.host = host or Host()
        self.path = tmp_path / st.ARRIVALS_NAME
        self.runs: set[str] = set()
        self.store = st.ArrivalStore(
            self.path, clock=lambda: self.clock.wall, run_known=lambda run_id: run_id in self.runs
        )
        self.inlet = il.EventInlet(
            self.store,
            self.host.hooks(),
            wall=lambda: self.clock.wall,
            monotonic=lambda: self.clock.mono,
            **kw,
        )

    def send(self, **overrides: Any) -> dict[str, Any]:
        event: dict[str, Any] = {"id": "e1", SRC: SOURCE, "type": FINISHED, "text": TEXT}
        event.update(overrides)
        return self.inlet.accept(event)

    def on_disk(self) -> st.ArrivalStore:
        """The file read afresh, as a restarted daemon would."""
        return st.ArrivalStore(self.path, clock=lambda: self.clock.wall)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)
