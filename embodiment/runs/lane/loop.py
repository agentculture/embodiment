"""The runs lane's own thread and its status (moved from :mod:`embodiment.runs.lane`)."""

from __future__ import annotations

import threading
from typing import Any

from embodiment.runs import book as book_module
from embodiment.runs.client import ClientError
from embodiment.runs.lane.common import DEGRADED_CORE_DOWN, DEGRADED_LANE_FAULT


class _LaneLoop:
    """The lane's thread: start, stop, the rounds, faults, and ``status()``."""

    # -- the lane's thread ---------------------------------------------------------------
    def start(self) -> None:
        """Put the book's tokens in the scrub set, then start following. Idempotent."""
        for run in self.book.unfinished():
            token = self.book.token(run.run_id) if run.run_id else None
            if token:
                self._add_secret(token)
        if self._thread is not None:
            return
        thread = threading.Thread(target=self._work, name="embodiment-runs", daemon=True)
        self._thread = thread
        thread.start()

    def request_stop(self) -> None:
        """Ask the thread to end; :meth:`stop` waits for it."""
        self._stop.set()

    def stop(self, deadline: float) -> bool:
        """Stop the thread within *deadline*. True when it ended."""
        self._stop.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, float(deadline)))
        return not thread.is_alive()

    def _work(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self._tick())

    def _tick(self) -> float:
        """One round; the seconds to wait before the next."""
        try:
            self.round()
        except ClientError as exc:  # the core does not answer (or a wrong version)
            return self._core_down(exc)
        except Exception as exc:  # noqa: BLE001  # a fault pauses the lane; never a dead thread
            return self._fault(type(exc).__name__)
        with self._lock:
            self._faults.clear()  # the outage is over: the next fault is recorded again
        return self._poll_s

    def _fault(self, name: str) -> float:
        """Each distinct fault once per outage (not once per process), then a pause."""
        self._count("faults", DEGRADED_LANE_FAULT)
        with self._lock:
            new = name not in self._faults
            self._faults.add(name)
        if new:
            self._record(DEGRADED_LANE_FAULT, name)
        return self._retry_s

    def _core_down(self, exc: BaseException) -> float:
        with self._lock:
            was, self._core = self._core, "down"
            self._last_error = DEGRADED_CORE_DOWN
        if was != "down":
            self._record(DEGRADED_CORE_DOWN, f"the lane cannot read the core: {type(exc).__name__}")
        return self._retry_s

    def round(self) -> None:
        """One pass: resend the plans no turn is sending, then read every unfinished run.
        Raises only when the core does not answer."""
        answered = self._resend()
        answered += self._reading.read_all()
        if answered:  # only a call the core answered says it is up
            with self._lock:
                self._core = "up"

    # -- status ---------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """``status()["runs"]``: on, counts by state, counters, the last error code."""
        by_state = dict.fromkeys(book_module.STATES, 0)
        for run in self.book.all():
            by_state[run.state] = by_state.get(run.state, 0) + 1
        thread = self._thread
        with self._lock:
            return {
                "enabled": True,
                "agent": self.config.agent_id,
                "harnesses": list(self.config.harnesses),
                "repos": list(self.config.repos),
                "lane": "running" if thread is not None and thread.is_alive() else "stopped",
                "core": self._core,
                "runs": by_state,
                **self._counts,
                "runs_failing": self._reading.failing(),
                "stops_pending": len(self._stop_wanted),
                "last_error": self._last_error,
                "last_submit_s": self._last_submit_s,
                "submit_deadline_s": self._submit_deadline,
                "unseen_arrivals": self.arrivals.unseen_count(),
                "tool_refusals": dict(self._tool_refusals),
                "gate": self.gate.status(),
            }
