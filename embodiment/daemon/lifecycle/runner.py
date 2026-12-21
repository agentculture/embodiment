"""embodiment.daemon.lifecycle.runner — the runner the detached child runs inside.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import hashlib
import os
import signal
import sys
import threading
import time
from typing import Any, Callable, Optional

from embodiment.daemon.lifecycle.constants import (
    _POLL_INTERVAL,
    DAEMON_EXIT_HARD,
    DAEMON_EXIT_TARGET_FAILED,
    DEFAULT_SHUTDOWN_DEADLINE,
    HARD_EXIT_CODE,
    PIDFILE_SCHEMA,
    SHUTDOWN_FAILED_CODE,
    STATE_RUNNING,
    TARGET_FAILED_CODE,
    THREADS_LINGERING_CODE,
)
from embodiment.daemon.lifecycle.pidfile import PidFile, Runnable, _process_start_time, _safe_token
from embodiment.daemon.lifecycle.stop_cmd import _reduced_state_snapshot
from embodiment.daemon.state import DaemonState
from embodiment.safe_reason import describe_exception


class DaemonRunner:
    """Runs one :class:`Runnable` inside the daemon process, with a hard bound.

    The watchdog is the whole point. A target parked in a blocking read cannot
    be woken by a signal (PEP 475 restarts the call), and a non-daemon worker
    thread keeps the interpreter alive after ``run`` returns. So once a stop is
    requested, a daemon thread counts down *shutdown_deadline* against plain
    booleans — never a lock a signal handler could have interrupted — and, if
    the graceful path has not finished, writes what is unfinished to the ledger
    **first** and then calls ``exit_process`` (``os._exit`` by default), which
    no parked thread can delay.
    """

    def __init__(
        self,
        runnable: Runnable,
        *,
        state: DaemonState,
        pidfile: Optional[PidFile] = None,
        target: Optional[str] = None,
        shutdown_deadline: float = DEFAULT_SHUTDOWN_DEADLINE,
        exit_process: Callable[[int], Any] = os._exit,
    ) -> None:
        self._runnable = runnable
        self._state = state
        self._pidfile = pidfile
        self._target = target
        self._shutdown_deadline = float(shutdown_deadline)
        self._exit_process = exit_process
        self.stop_event = threading.Event()
        self._stop_requested = False
        self._stop_reason = ""
        self._finished = False
        self._exiting = False
        self._exit_lock = threading.Lock()

    def request_stop(self, reason: str = "signal") -> None:
        """Ask the daemon to stop and arm the watchdog. Safe from a signal handler.

        The boolean is set *before* the event, because the watchdog reads only
        the boolean: its bound must not depend on a lock that a signal arriving
        mid-``Event.set`` could have left contended.

        *reason* is kept, not discarded: a hard exit and the pidfile's exit
        record both name it, so ``status`` after the fact can say whether the
        daemon was stopped by a signal, by its own target returning, or by the
        control API — three outcomes that otherwise look identical. It is
        stored raw and sanitised only where it is written, because this can
        run inside a signal handler and must stay a plain assignment.
        """
        self._stop_reason = reason
        self._stop_requested = True
        self.stop_event.set()

    def _on_signal(self, signum: int, _frame: Any) -> None:
        self.request_stop(f"signal-{signum}")

    def _watch(self) -> None:
        while not self._stop_requested:
            if self._exiting or self._finished:
                return
            time.sleep(_POLL_INTERVAL)
        deadline = time.monotonic() + self._shutdown_deadline
        while time.monotonic() < deadline:
            if self._exiting:
                return
            time.sleep(_POLL_INTERVAL)
        self._finalise(DAEMON_EXIT_HARD, hard=True)

    def _mark_running(self) -> None:
        """Take the pidfile record to ``running``. Ordering is load-bearing.

        This is what :func:`start` waits for, so it must happen *after* the
        signal handlers are installed and the watchdog is up — never before.
        Announcing readiness first leaves a window in which the daemon is
        stoppable by name but not yet stoppable in fact: a ``SIGTERM`` landing
        there takes the default action, killing the process before it can write
        its clean-exit marker, and ``status`` then reports a deliberate stop as
        ``dead (unclean)``. That race was measured, not imagined.
        """
        if self._pidfile is None:
            return
        record, _ = self._pidfile.read()
        base = dict(record or {})
        base.update(
            {
                "schema": PIDFILE_SCHEMA,
                "pid": os.getpid(),
                "state": STATE_RUNNING,
                "started_at": time.time(),
                # Authoritative: read by the process it identifies.
                "start_time": _process_start_time(os.getpid()),
                "daemon_state": _reduced_state_snapshot(self._state),
            }
        )
        if self._target:
            base["target"] = self._target
        self._pidfile.write(base)

    def run(self, *, install_signal_handlers: bool = True) -> int:
        """Run the target to completion, then exit the process. Never returns normally."""
        if install_signal_handlers:
            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    signal.signal(sig, self._on_signal)
                except (ValueError, OSError) as exc:
                    self._state.ledger.append(
                        SHUTDOWN_FAILED_CODE,
                        f"could not install a handler for signal {int(sig)}: "
                        f"{describe_exception(exc)}",
                    )
        threading.Thread(target=self._watch, name="embodiment-daemon-watchdog", daemon=True).start()
        self._mark_running()
        self._state.operational_log.write("started", pid=os.getpid())

        code = 0
        try:
            result = self._runnable.run(self.stop_event)
            code = result if isinstance(result, int) and not isinstance(result, bool) else 0
        except Exception as exc:  # noqa: BLE001  # a target's failure is recorded, never raised
            self._state.ledger.append(
                TARGET_FAILED_CODE, f"the daemon target raised {describe_exception(exc)}"
            )
            code = DAEMON_EXIT_TARGET_FAILED

        # Stopping either way now, so the watchdog bounds the shutdown call too.
        self.request_stop("run-returned")
        shutdown = getattr(self._runnable, "shutdown", None)
        if callable(shutdown):
            try:
                shutdown(self._shutdown_deadline)
            except Exception as exc:  # noqa: BLE001  # recorded, never raised
                self._state.ledger.append(
                    SHUTDOWN_FAILED_CODE,
                    f"the daemon target's shutdown raised {describe_exception(exc)}",
                )
        self._finished = True
        self._finalise(code, hard=False)
        return code  # pragma: no cover - _finalise exits the process

    def _lingering(self) -> tuple[int, str]:
        """Non-daemon threads that would hold the interpreter open: ``(count, digest)``.

        The count and a digest — **never the names**. A thread name is chosen
        by the daemon *application*, so a host that names a worker after what
        it is working on would put that text straight into a degradation
        record. Attacking this module's own records is how that leak was
        found: a marker planted in a thread name came back out of the ledger
        verbatim, because sanitising the charset does nothing to a marker that
        is already alphanumeric. The digest keeps the useful property — the
        same set of stuck threads produces the same digest twice — without
        writing anything the host supplied.
        """
        current = threading.current_thread()
        names = sorted(
            thread.name
            for thread in threading.enumerate()
            if thread is not current and not thread.daemon and thread.is_alive()
        )
        if not names:
            return 0, "none"
        digest = hashlib.sha256("\x00".join(names).encode("utf-8", "surrogateescape")).hexdigest()
        return len(names), digest[:16]

    def _finalise(self, code: int, *, hard: bool) -> None:
        """Record what is unfinished, mark the pidfile, then exit. One code path."""
        with self._exit_lock:
            if self._exiting:
                return
            self._exiting = True

        count, digest = self._lingering()
        if hard:
            self._state.ledger.append(
                HARD_EXIT_CODE,
                f"hard exit {self._shutdown_deadline}s after a stop was requested "
                f"({_safe_token(self._stop_reason or 'unknown')}); "
                f"{count} non-daemon thread(s) still running (name digest {digest})",
            )
        elif count:
            self._state.ledger.append(
                THREADS_LINGERING_CODE,
                f"{count} non-daemon thread(s) still running at exit (name digest {digest})",
            )
        self._state.operational_log.write("stopped", exit_code=code, hard_exit=hard)
        self._mark_exited(code, hard=hard, lingering=count)
        _flush_stdio()
        self._exit_process(code)

    def _mark_exited(self, code: int, *, hard: bool, lingering: int) -> None:
        """Write the clean-exit marker that separates 'stopped' from 'dead'."""
        if self._pidfile is None:
            return
        record, _ = self._pidfile.read()
        base = dict(record or {})
        base.update(
            {
                "schema": PIDFILE_SCHEMA,
                "state": "exited",
                "exit_code": code,
                "hard_exit": hard,
                "unfinished_threads": lingering,
                "stop_reason": _safe_token(self._stop_reason) if self._stop_reason else None,
                "stopped_at": time.time(),
                "daemon_state": _reduced_state_snapshot(self._state),
            }
        )
        base.setdefault("pid", os.getpid())
        self._pidfile.write(base)


def _flush_stdio() -> None:
    """Flush the streams ``os._exit`` would otherwise discard. Never raises."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            continue


def run_daemon(
    runnable: Runnable,
    *,
    state: DaemonState,
    pidfile: Optional[PidFile] = None,
    target: Optional[str] = None,
    shutdown_deadline: float = DEFAULT_SHUTDOWN_DEADLINE,
    exit_process: Callable[[int], Any] = os._exit,
    install_signal_handlers: bool = True,
) -> int:
    """Convenience wrapper over :class:`DaemonRunner` — the same code path."""
    return DaemonRunner(
        runnable,
        state=state,
        pidfile=pidfile,
        target=target,
        shutdown_deadline=shutdown_deadline,
        exit_process=exit_process,
    ).run(install_signal_handlers=install_signal_handlers)
