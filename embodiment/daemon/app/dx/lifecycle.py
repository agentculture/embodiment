"""embodiment.daemon.app.dx.lifecycle — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The lifecycle. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from embodiment.daemon.app.codes import (
    APP_PUBLISH_FAILED,
    APP_SHUTDOWN_INCOMPLETE,
    APP_TURN_FAILED,
    _describe,
)
from embodiment.daemon.app.config import AppCloseReport
from embodiment.daemon.app.names import (
    _EARS_CLOSE_WAIT_SHARE,
    _EARS_STEP_END,
    _EARS_STEP_FRACTION,
    _SUMMARY_STEP_FRACTION,
    close_budget_for,
)
from embodiment.daemon.lifecycle import DEFAULT_SHUTDOWN_DEADLINE


class _LifecycleMixin:
    """DaemonApp: the lifecycle."""

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self) -> None:
        """Bring the daemon up: the dashboard, the workers, and — only with
        ``listen_on_start`` — the ear. Idempotent.

        Live voice is opt-in (d6): without the flag no ear is attached and the
        ``mic`` event says so, so the page's Live button reads Off; pressing it
        is ``_control_start_voice``, which attaches the same default ear.
        """
        with self._lock:
            if self._started or self._closed:
                return
            self._started = True
        self._log("started", target="embodiment.daemon.app")
        self._publish("state", {"component": "daemon", "status": "starting"})
        if self._config.listen_on_start:
            self._attach_default_ear()
        else:
            self._publish_mic()
        self._start_server()
        self._start_turn_thread()
        self._start_drain_worker()
        self._start_backfill()
        self._start_library_worker()
        self._start_settle_watch()
        self._start_capabilities()
        self._start_mesh()
        self._start_runs()
        self._start_arrival_turns()
        self._start_run_claims()
        self._publish("state", {"component": "daemon", "status": "running"})

    def run(self, stop_event: threading.Event) -> int:
        """Block until *stop_event*, then shut down within a bound. Never raises."""
        self.start()
        try:
            while not stop_event.wait(max(0.01, float(self._config.poll_interval_s))):
                self.pump()
        except Exception as exc:  # noqa: BLE001  # a daemon loop must not die on a fault
            self._record(APP_TURN_FAILED, _describe(exc))
        finally:
            self.close(deadline=self._config.shutdown_deadline)
        return 0

    def pump(self) -> None:
        """One tick of the daemon's own clock: out-features, the drain, the bus clock.

        The drain pass is SCHEDULED here, never run here (plan risk r7):
        ``forget_source`` and ``Spool.pending`` can overrun a 0.25 s budget, and
        a heartbeat that waits on them is a bus clock that slips. ``pump`` sets
        one event; the drain worker wakes on it and runs ONE
        :meth:`~embodiment.daemon.drain.Drain.drain_once` bounded by
        :func:`~embodiment.daemon.drain.budget_for` of the poll interval — so
        the inbox is drained at the heartbeat, within a budget, and ``pump``
        itself costs an ``Event.set``. A kick that lands while a pass is still
        running is coalesced into the next pass, not queued.
        """
        self._drain_out_features()
        self._kick_drain()
        try:
            self._bus.tick(self._clock())
        except Exception as exc:  # noqa: BLE001  # an injected bus is not trusted
            self._record(APP_PUBLISH_FAILED, f"tick: {_describe(exc)}")

    def shutdown(self, deadline: float = DEFAULT_SHUTDOWN_DEADLINE) -> AppCloseReport:
        """The name :class:`embodiment.daemon.lifecycle.DaemonRunner` calls.

        *deadline* is the RUNNER's watchdog bound, so the close budget is
        derived below it here exactly as :func:`main` derives the config's —
        one clock, whichever path reaches ``close`` first.
        """
        return self.close(deadline=close_budget_for(deadline))

    def close(self, deadline: float = 5.0) -> AppCloseReport:
        """Stop everything within *deadline*, reporting what is unfinished.

        Idempotent and never raises. The order is deliberate. ``_stopping``
        is set before any step, so no new turn can start once close begins —
        which is what lets the **session summary run first** (``d9``): it is a
        model call, and it is the only step whose work is lost if it is
        skipped, because every other part closes again on the next stop. Then
        the ear (nothing new arrives), the ears session, the turn worker, the
        parts a turn depends on, and the bus last — so every degradation
        recorded on the way out is still published.
        """
        with self._lock:
            if self._closed:
                report = self._close_report or AppCloseReport(closed=True, already_closed=True)
                return AppCloseReport(**{**report.to_dict(), "already_closed": True})
            self._closed = True
            # The bound the EAR will be given, derived here — before anything
            # can start stopping — because both paths that close it must use
            # the same number: the listening coroutine's own finally (which
            # usually gets there first, since setting ``_stopping`` ends its
            # stream) and :meth:`_stop_ears`. Handing the client the whole
            # shutdown deadline from one path and a slice of it from the other
            # is what made the waiter time out on a healthy close.
            self._ears_close_bound = max(
                0.05, max(0.1, float(deadline)) * _EARS_STEP_FRACTION * _EARS_CLOSE_WAIT_SHARE
            )
            self._stopping = True
        started = self._clock()
        budget = max(0.1, float(deadline))
        self._worker_stop.set()
        self._settle_kick.set()  # the settle watch waits on its kick, not on the stop
        if self._library is not None:
            # Now, not at its step: the tick winds down (at its next chunk) while
            # the steps before it run, so its join below rarely waits at all.
            self._library.stop.set()
        if self._runs is not None:
            self._runs.request_stop()  # the lane winds down while the steps below run

        def step(fraction: float, call: Callable[[float], bool]) -> bool:
            """One shutdown step, under the slice of the budget it is allowed."""
            share = self._share(started, budget, fraction)
            return self._bounded(lambda: call(share), share)

        # FIRST, and with its own share: the one step whose work is lost if it
        # does not happen (d9). Everything below closes again on the next stop.
        session_closed = step(_SUMMARY_STEP_FRACTION, self._close_session)
        endpoint_closed = step(
            0.63,
            lambda d: self.detach_ear(publish=False, deadline=d).attached is False
            and self._reap_endpoints(d),
        )
        ears_stopped = step(_EARS_STEP_END, self._stop_ears)
        # Before the turn worker: an agent turn in flight on the mesh worker is a model
        # call, and nothing is sent to the mesh once its client is closed.
        mesh_stopped = step(0.84, self._stop_mesh)
        # The runs lane only reads the core; its stop was asked for at the top of close.
        runs_stopped = step(
            0.855,
            lambda d: self._stop_runs(d) & self._stop_arrival_turns(d) & self._stop_run_claims(d),
        )
        turn_stopped = step(0.87, self._stop_turn_thread)
        abandoned = self._turn_queue.qsize()
        # Recall jobs in flight are READS: a late one is dropped as closed and
        # counted, and waiting for it is best effort — it is not "unfinished".
        step(0.89, self._settle_recalls)
        voice_closed = step(0.92, self._close_voice)
        server_stopped = step(0.95, self._stop_server)
        # The settle watch only reads logs and replaces one small file atomically,
        # so it shares the library's slot rather than taking one of its own.
        # The capabilities poll (t12) is one GET at a time; it shares the slot too.
        library_stopped = step(
            0.955,
            lambda d: self._stop_library(d) & self._stop_settle(d) & self._stop_capabilities(),
        )
        # The drain's share sits BEFORE memory closes, so a batch the worker
        # was part-way through (or one enqueued just before the stop) gets one
        # last bounded pass while the store still takes writes; whatever does
        # not fit stays in the inbox and is applied on the next start.
        drain_stopped = step(0.965, self._stop_drain)
        backfill_stopped = step(0.975, self._stop_backfill)
        memory_closed = step(0.985, self._close_memory)

        self._publish("state", {"component": "daemon", "status": "stopped"})
        bus_closed = step(1.0, self._close_bus)

        report = AppCloseReport(
            closed=True,
            already_closed=False,
            ears_stopped=ears_stopped,
            turn_thread_stopped=turn_stopped,
            turns_abandoned=abandoned,
            voice_closed=voice_closed,
            endpoint_closed=endpoint_closed,
            server_stopped=server_stopped,
            session_closed=session_closed,
            memory_closed=memory_closed,
            bus_closed=bus_closed,
            drain_stopped=drain_stopped,
            backfill_stopped=backfill_stopped,
            library_stopped=library_stopped,
            mesh_stopped=mesh_stopped,
            runs_stopped=runs_stopped,
            elapsed_s=self._clock() - started,
        )
        with self._lock:
            self._close_report = report
        if report.unfinished:
            self._record(APP_SHUTDOWN_INCOMPLETE, "unfinished: " + ",".join(report.unfinished))
        self._log("stopped", unfinished=list(report.unfinished))
        return report

    def _bounded(self, call: Callable[[], Any], deadline: float) -> bool:
        """Run one shutdown step on a worker thread, bounded by *deadline*.

        Lesson 2, found by attacking this module: a seam that ignores the
        deadline it was given (a memory layer whose ``close`` hangs, a server
        that will not stop) made :meth:`close` itself unbounded — the one
        method the daemon's own watchdog is relying on to come back. Each step
        now gets a thread of its own and a join; a step that does not finish
        is reported as unfinished rather than waited for.
        """
        box: list[bool] = []

        def work() -> None:
            try:
                # Completing IS the success. A step with no verdict of its own
                # returns nothing and counts as done; only an explicit False
                # (a step that really did fail) reads as failure. Before this,
                # such a step had to end in `return True`, a sentinel that says
                # nothing and that every reader had to have explained to them.
                box.append(call() is not False)
            except Exception as exc:  # noqa: BLE001  # a step that raises is a step that failed
                self._record(APP_SHUTDOWN_INCOMPLETE, _describe(exc))
                box.append(False)

        worker = threading.Thread(target=work, name="embodiment-shutdown", daemon=True)
        worker.start()
        worker.join(timeout=max(0.05, deadline))
        return bool(box and box[0])

    def _share(self, started: float, budget: float, fraction: float) -> float:
        """The deadline for the step that must be done by *fraction* of the budget."""
        return max(0.05, (started + budget * fraction) - self._clock())
