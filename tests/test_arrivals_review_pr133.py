"""The review of pull request 133 (2026-12-15): events, arrivals and their files.

- M3 (embodiment issue 134): a relayed event that names a conversation another agent holds
  over the mesh goes to the default conversation and is counted; the question is asked
  before the inlet's lock is taken. In depth: a turn the daemon starts for an arrival never
  runs in a session the mesh lane holds.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from embodiment.daemon import arrival_turns as at
from tests import test_daemon_app as base
from tests.test_arrivals_default import conv_of, default_rig
from tests.test_arrivals_inlet import EXISTING, Host
from tests.test_daemon_arrival_turns import _world

harness = base.harness

AGENT_CONV = "agent-conv-1"


class LockWatchingHost(Host):
    """A host that notes whether the inlet's lock was held when it was asked."""

    def __init__(self) -> None:
        super().__init__(existing=(EXISTING, AGENT_CONV))
        self.agents.add(AGENT_CONV)
        self.inlet: Any = None
        self.asked_under_lock: list[bool] = []

    def agent_conversation(self, conversation_id: str) -> bool:
        self.asked_under_lock.append(self.inlet._lock.locked())
        return super().agent_conversation(conversation_id)


def _rig(tmp_path: Path) -> Any:
    host = LockWatchingHost()
    rig = default_rig(tmp_path, host=host)
    host.inlet = rig.inlet
    return rig


# ── M3: an event never lands in an agent's conversation ─────────────────────────────


class TestAnEventNamingAnAgentConversation:
    def test_it_goes_to_the_default(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        rig.send()
        rig.send(id="e2", conversation=AGENT_CONV)
        assert conv_of(rig, "e2") == conv_of(rig, "e1")

    def test_it_never_lands_in_the_agents_conversation(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        rig.send(conversation=AGENT_CONV)
        assert conv_of(rig, "e1") != AGENT_CONV

    def test_it_is_still_accepted(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        assert rig.send(conversation=AGENT_CONV)["outcome"] == il.ACCEPTED

    def test_it_is_counted(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        rig.send(conversation=AGENT_CONV)
        assert rig.inlet.status()[il.AGENT_NAMED_COUNTER] == 1

    def test_a_conversation_gwen_has_is_not_counted(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        rig.send(conversation=EXISTING)
        assert rig.inlet.status()[il.AGENT_NAMED_COUNTER] == 0

    def test_the_question_is_asked_before_the_lock_is_taken(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        rig.send(conversation=AGENT_CONV)
        assert rig.host.asked_under_lock == [False]

    def test_an_event_naming_no_conversation_asks_nothing(self, tmp_path: Path) -> None:
        rig = _rig(tmp_path)
        rig.send()
        assert rig.host.asked_under_lock == []


# ── M3 in depth: the daemon never starts a turn in a mesh session ──────────────────


class TestTheDaemonNeverStartsATurnInAnAgentsSession:
    def _agent_world(self, harness: Any, tmp_path: Path) -> Any:
        w = _world(harness, tmp_path)
        w.live()
        session = SimpleNamespace(session_id=AGENT_CONV)
        with w.app._lock:
            w.app._mesh_agents["peer"] = session
        w.arrive(conversation=AGENT_CONV, level=st.URGENT)
        return w

    def test_nothing_is_started(self, harness: Any, tmp_path: Path) -> None:
        w = self._agent_world(harness, tmp_path)
        before = len(w.script.calls)
        w.tick()
        assert len(w.script.calls) == before

    def test_a_declared_code_is_recorded(self, harness: Any, tmp_path: Path) -> None:
        w = self._agent_world(harness, tmp_path)
        w.tick()
        assert at.ARRIVAL_TURN_AGENT_SESSION in w.h.ledger_codes()

    def test_the_session_is_refused_directly(self, harness: Any, tmp_path: Path) -> None:
        w = self._agent_world(harness, tmp_path)
        arrival = {at.CONVERSATION_ID: AGENT_CONV, "source": "workflow", "kind": "event"}
        assert w.app._arrival_session(arrival) == (None, "")
