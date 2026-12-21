"""Shared helpers for the ``test_arrival_turns`` parts."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Optional

from embodiment.arrivals import store as st
from embodiment.daemon import arrival_turns as at

START = 1_800_000_000.0

CONV = "conv-1"

OTHER = "conv-2"

TEXT = "The tests pass now."


class Clock:
    def __init__(self, t: float = START) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class _Turn:
    """An operator turn stands in: any object a weak reference can point at."""


def _store(tmp_path: Any, wall: Clock) -> st.ArrivalStore:
    return st.ArrivalStore(tmp_path / st.ARRIVALS_NAME, clock=wall)


def _add(store: st.ArrivalStore, event_id: str, level: str = st.NORMAL, **kw: Any) -> None:
    fields = {"conversation_id": CONV, "text": TEXT, "origin": st.ORIGIN_RUN, "kind": "done"}
    fields.update(kw)
    text = fields.pop("text")
    result = store.add(event_id, level, "run", text, START, **fields)
    assert result.ok


class Host:
    """The daemon's side: busy or not, a session, the completion, the write."""

    def __init__(self, reply: str = "the run finished", **kw: Any) -> None:
        self.is_busy = False
        self.reply = reply
        self.silence: Optional[str] = None
        self.fallback: Optional[str] = None
        self.write_ok = True
        self.turns: list[at.ArrivalTurn] = []
        self.written: list[str] = []
        self.recorded: list[str] = []
        self.during: Any = kw.get("during")
        self.session_found = kw.get("session_found", True)
        self.silenced: list[str] = []
        self.sessions_asked = 0

    def host(self) -> at.ArrivalHost:
        return at.ArrivalHost(
            busy=lambda: self.is_busy,
            session_for=self._session_for,
            complete=self._complete,
            write=self._write,
            record=lambda code, reason: self.recorded.append(code),
            silent=lambda turn, reason: self.silenced.append(reason),
        )

    def _session_for(self, arrival: dict[str, Any]) -> tuple[Any, str]:
        self.sessions_asked += 1
        if not self.session_found:
            return None, ""
        return object(), arrival.get("conversation_id") or "live"

    def _complete(self, turn: at.ArrivalTurn, session: Any) -> tuple[Any, Optional[str]]:
        self.turns.append(turn)
        if self.during is not None:
            self.during()
        result = SimpleNamespace(spoken="" if self.silence else self.reply, silence=self.silence)
        return result, self.fallback

    def _write(self, turn: at.ArrivalTurn, session: Any, reply: str) -> bool:
        self.written.append(reply)
        return self.write_ok


def _turns(tmp_path: Any, **kw: Any) -> tuple[at.ArrivalTurns, st.ArrivalStore, Clock]:
    wall = Clock()
    store = _store(tmp_path, wall)
    clock = Clock(100.0)
    kw.setdefault("enabled", True)  # the lane is off unless it is turned on
    return at.ArrivalTurns(store, wall=wall, clock=clock, **kw), store, clock
