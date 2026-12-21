"""embodiment.daemon.arrival_turns.service — the arrival turns service.

Moved out of ``embodiment.daemon.arrival_turns`` unchanged; ``arrival_turns`` re-exports every name.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional, Sequence

from embodiment.daemon.arrival_fence import (
    ARRIVAL_ID,
    ARRIVAL_MAX_AGE_S,
    MAX_URGENT_REPEATS,
    ArrivalFence,
    fresh,
)
from embodiment.daemon.arrival_turns.pump import _ArrivalPump
from embodiment.daemon.arrival_turns.tick import _ArrivalTick
from embodiment.daemon.arrival_turns.types import (
    _COUNTERS,
    _ENTERED,
    ARRIVAL_TURN_WINDOW_S,
    ENV_PROACTIVE_TURNS,
    MAX_ARRIVAL_TURN_ATTEMPTS,
    MAX_ARRIVAL_TURNS,
    STARTING_LEVELS,
    ArrivalTurn,
    _Cap,
)


class ArrivalTurns(_ArrivalTick, _ArrivalPump):
    """The arrivals' way into turns, and the turns the daemon starts. Never raises."""

    def __init__(
        self,
        store: Any,
        *,
        enabled: bool = False,
        switch_valid: bool = True,
        wall: Callable[[], float] = time.time,
        clock: Callable[[], float] = time.monotonic,
        still_waiting: Optional[Callable[[dict[str, Any]], bool]] = None,
    ) -> None:
        self._store = store
        self._enabled = bool(enabled)
        self._switch_valid = bool(switch_valid)
        self._wall = wall
        self._clock = clock
        self._fence = ArrivalFence(store, wall=wall, still_waiting=still_waiting)
        self._lock = threading.Lock()
        self._generation = 0
        self._cap = _Cap()
        self._counts = dict.fromkeys(_COUNTERS, 0)
        self._noted: set[tuple[str, str]] = set()
        self._attempts: dict[str, int] = {}
        self._retry_at: Optional[float] = None
        self._faults: set[str] = set()
        self._kick = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def has_store(self) -> bool:
        return self._store is not None

    # -- reading the store ---------------------------------------------------------------

    def _startable(self) -> list[dict[str, Any]]:
        """Every arrival that may start a turn now, oldest first."""
        if self._store is None:
            return []
        now = self._wall()
        with self._lock:
            attempts = dict(self._attempts)
        return [
            a
            for a in self._store.list(unseen_only=True)
            if fresh(a, now)
            and a.get("level") in STARTING_LEVELS
            and attempts.get(a[ARRIVAL_ID], 0) < MAX_ARRIVAL_TURN_ATTEMPTS
        ]

    def _note_once(self, counter: str, arrivals: Sequence[dict[str, Any]]) -> None:
        with self._lock:
            for arrival in arrivals:
                key = (counter, arrival[ARRIVAL_ID])
                if key not in self._noted:
                    self._noted.add(key)
                    self._counts[counter] += 1

    def _count(self, counter: str) -> None:
        with self._lock:
            self._counts[counter] += 1

    # -- the operator's turns ------------------------------------------------------------

    def operator_turn(self) -> None:
        """A turn took the conversation (or completes in it): a daemon-started turn in
        flight gives way, whether or not that turn ever reaches a completion."""
        with self._lock:
            self._generation += 1

    def take(self, turn: Any, conversation: str) -> str:
        """The fenced block for *turn*'s next completion (:meth:`ArrivalFence.take`)."""
        return self._fence.take(turn, conversation)

    def taken(self, turn: Any) -> tuple[str, ...]:
        """The arrival ids *turn* rendered into its fence and will mark read."""
        return self._fence.taken(turn)

    def carries(self, turn: Any) -> bool:
        """Whether an arrival's text (read now, or shown again) is in *turn*'s prompt."""
        return self._fence.carries(turn)

    def entered(self, turn: Any, answered: bool) -> int:
        """*turn*'s completion ended; when it *answered*, what it rendered is read."""
        changed = self._fence.entered(turn, answered)
        with self._lock:
            self._counts[_ENTERED] += changed
        return changed

    # -- the turns the daemon starts -----------------------------------------------------

    def superseded(self, turn: ArrivalTurn) -> bool:
        with self._lock:
            return self._generation != turn.generation

    # -- the worker ----------------------------------------------------------------------

    # -- status --------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """``status()["proactive"]``: the switch, the cap, and counters that move."""
        waiting = len(self._startable())
        with self._lock:
            in_window = self._cap.in_window(self._clock())
            counts = dict(self._counts)
        return {
            "enabled": self._enabled,
            "switch": ENV_PROACTIVE_TURNS,
            "switch_valid": self._switch_valid,
            "default": "off",
            "turn_on_with": f"{ENV_PROACTIVE_TURNS}=on",
            **counts,
            "waiting": waiting,
            "cap": {
                "turns": MAX_ARRIVAL_TURNS,
                "window_s": ARRIVAL_TURN_WINDOW_S,
                "in_window": in_window,
            },
            "max_age_s": ARRIVAL_MAX_AGE_S,
            "urgent_repeats": MAX_URGENT_REPEATS,
        }
