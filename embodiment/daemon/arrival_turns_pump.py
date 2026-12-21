"""embodiment.daemon.arrival_turns_pump — the pump thread of arrival turns.

Moved out of ``embodiment.daemon.arrival_turns`` unchanged; ``arrival_turns`` re-exports every name.
"""

from __future__ import annotations

import threading

from embodiment.daemon.arrival_turns_types import (
    _FAULTS,
    ARRIVAL_TURN_FAULT,
    ARRIVAL_TURN_FAULT_PAUSE_S,
    ARRIVAL_TURN_POLL_S,
    ArrivalHost,
)


class _ArrivalPump:
    """Methods of ``ArrivalTurns``, moved here unchanged."""

    def kick(self) -> None:
        """Look now (a new arrival was stored, or a turn ended)."""
        self._kick.set()

    def _safe_tick(self, host: ArrivalHost) -> bool:
        """One tick that never ends the worker: a fault is counted, recorded once per
        distinct fault per outage (the runs lane's rule), and ``False`` asks for a pause."""
        try:
            self.tick(host)
        except Exception as exc:  # noqa: BLE001  # a fault pauses the worker; never a dead thread
            name = type(exc).__name__
            with self._lock:
                self._counts[_FAULTS] += 1
                new = name not in self._faults
                self._faults.add(name)
            if new:
                host.record(ARRIVAL_TURN_FAULT, name)  # the daemon's record never raises
            return False
        with self._lock:
            self._faults.clear()  # the outage is over: the next fault is recorded again
        return True

    def start(
        self,
        host: ArrivalHost,
        stop: threading.Event,
        poll_s: float = ARRIVAL_TURN_POLL_S,
        fault_pause_s: float = ARRIVAL_TURN_FAULT_PAUSE_S,
    ) -> threading.Thread:
        """The worker thread: one tick per kick or per *poll_s*, until *stop*."""

        def loop() -> None:
            while not stop.is_set():
                self._kick.wait(poll_s)
                self._kick.clear()
                if stop.is_set():
                    return
                if not self._safe_tick(host):
                    stop.wait(fault_pause_s)

        thread = threading.Thread(target=loop, name="embodiment-arrival-turns", daemon=True)
        self._thread = thread
        thread.start()
        return thread

    def stop(self, stop: threading.Event, deadline: float) -> bool:
        """Set *stop*, wake the worker and wait for it within *deadline*."""
        stop.set()
        self._kick.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, float(deadline)))
        return not thread.is_alive()
