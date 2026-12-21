"""embodiment.daemon.app.dx.barge_lane — the threads the barge-in decider runs on.

One decision lane: every decision runs on ONE worker thread, in the order the transcripts
arrived, so two segments of one interruption are decided, and their words submitted as
turns, in the order they were heard (review of PR 141, S2). One daemon timer per armed bound.
"""

from __future__ import annotations

import queue
import threading
from typing import Callable

Job = Callable[[], None]


def start_timer(delay: float, job: Job) -> object:
    """The default bound timer: one daemon timer thread per armed bound."""
    timer = threading.Timer(delay, job)
    timer.daemon = True
    timer.start()
    return timer


class DecisionLane:
    """``lane(job)`` queues *job*; one daemon worker runs the jobs in order. Never raises out
    of a job: each job catches its own faults (the daemon's decision does), and one that does
    not is dropped so the lane keeps running."""

    def __init__(self) -> None:
        self._jobs: "queue.Queue[Job]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        #: Jobs that raised out (the daemon's never do; counted, not recorded).
        self.dropped = 0

    def __call__(self, job: Job) -> None:
        self._jobs.put_nowait(job)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="embodiment-barge-decide", daemon=True
                )
                self._thread.start()

    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                job()
            except Exception:  # noqa: BLE001  # the lane outlives a job that raised
                self.dropped += 1  # the job records its own faults; this only counts it
