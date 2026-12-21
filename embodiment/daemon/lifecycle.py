"""embodiment.daemon.lifecycle — how the daemon is started, found, reported on, stopped.

Task ``t5`` of the ``realtime-embodiment-app`` plan. The daemon *application*
is task ``t15``'s (``embodiment/daemon/app.py``); what this module owns is the
lifecycle around one: the exclusive claim on being the running daemon, the
detached spawn, the truthful report, and the bounded stop.

The seam t15 plugs into
-----------------------
A daemon application is any object with ``run(stop_event) -> int | None``
(:class:`Runnable`). It is named to :func:`start` as a dotted path,
``package.module:attribute``, where the attribute is a **zero-argument factory
returning the runnable**. :data:`DEFAULT_TARGET` is
``embodiment.daemon.app:main``, task t15's module. A target that cannot be
imported fails as a clean environment error naming it, never a traceback, and
nothing is spawned. An optional ``shutdown(deadline)`` method is called on the
way out.

Single instance, and why a pidfile is not enough
------------------------------------------------
A pidfile containing a number has two failure modes this module refuses to
inherit. Two ``start`` invocations can each read "no pidfile" and both spawn;
and a pid outlives its process, so a *reused* pid makes a dead daemon look
alive (and makes ``stop`` signal a stranger). Both are closed by making the
pidfile an **exclusive lock**: :class:`PidFile` holds ``fcntl.flock`` with
``LOCK_EX | LOCK_NB`` for the daemon's whole life, so

* a second ``start`` cannot win the race — it loses the lock, full stop; and
* **liveness is the lock, never the number.** A reader asks the kernel whether
  anyone holds it, so pid reuse is structurally irrelevant: a reused pid never
  holds *this* file's lock. The pid in the record is used only to address a
  signal to a daemon the lock has already proved alive, and even then a pid
  that must never be signalled (``<= 1``, this process, its parent) is refused
  and recorded rather than obeyed.

The lock is acquired by the *parent* and inherited by the child through
``pass_fds``: ``flock`` belongs to the open file description, which fork/exec
duplicates, so the child keeps the lock after the parent closes its copy. That
ordering is what makes the claim atomic — the daemon is single-instance from
before the child exists, not from whenever it gets around to locking.

A *stale* pidfile — one whose lock is free — is a previous process's leftover.
:func:`start` reclaims it and records one degradation naming the dead pid
(:data:`STALE_PIDFILE_RECLAIMED_CODE`), because a nonzero count of those is
evidence of unclean deaths, not housekeeping to do quietly (C3).

Clean stop and unclean death are different facts
------------------------------------------------
The daemon rewrites its own pidfile record to ``state: "exited"`` on the way
out. So a free lock plus an ``exited`` record reads as **stopped**; a free lock
with the record still saying ``running`` reads as **dead (unclean)** and
``status`` carries the last ledger entries with it. A ``SIGKILL``-ed daemon
cannot write that marker, which is correct: an escalated stop *is* an unclean
death, and it is recorded as one at both ends.

Which candidate directory speaks
--------------------------------
:func:`status` and :func:`stop` look in every entry of
``candidate_state_dirs()`` so a daemon that fell back during bootstrap is still
found. That search **promotes a live daemon and nothing else**: a live lock in
any candidate is the answer (and the report names the directory it was found
in), but with nothing live the answer is the *primary* directory's own state.
Another candidate's record rides along as a secondary note
(:attr:`StatusReport.other_candidates`), and :func:`start` reclaims a stale one
exactly as it reclaims the primary's. The machine-wide fallback directory is
shared by every invocation on the box and nothing but a ``start`` ever clears
it, so letting a corpse there win the headline made ``embodiment status``
report ``dead (unclean)`` on a healthy machine until someone deleted a file in
``/tmp`` by hand.

Daemonisation: ``Popen(start_new_session=True)``, not a double fork
-------------------------------------------------------------------
Chosen deliberately. A double fork inherits the CLI process's imported
modules, threads, atexit handlers and open files; ``Popen`` re-execs a clean
interpreter with only the fds we hand it. ``start_new_session=True`` is the
``setsid`` the double fork existed to perform — new session, no controlling
terminal — so closing the launching terminal cannot take the daemon with it.
``stdin`` is ``/dev/null``; ``stdout`` and ``stderr`` both go to
``<state dir>/daemon.err`` (0600), never the operator's terminal. The child's
cwd is the state directory, which is private and provably outside any git
checkout — eidetic resolves its store from the cwd, so a daemon inheriting a
repo cwd could write room conversation into a committed store (CLAUDE.md,
"Privacy of the room").

A pid is not an identity
------------------------
``stop`` re-proves, **immediately before each signal**, that the process it is
about to signal is still the daemon: the lock is still held, the pidfile still
names the same pid, and that pid's *process start time* (``/proc/<pid>/stat``
field 22, fixed for the life of a process) still matches the one recorded when
the daemon started. Evaluating liveness once and then signalling is the bug
this closes: if the daemon exits in the gap and the kernel recycles its pid to
another process of the same user, that stranger receives the ``SIGTERM`` and
then the ``SIGKILL``. Neither :func:`_signallable` nor an ``EPERM`` catches it,
because the stranger is ours to signal.

A mismatch is never a signal: it records :data:`STOP_TARGET_CHANGED_CODE` — a
named code and a fixed reason, never anything about the stranger — and falls
through to :func:`_wait_for_release`, which decides "stopped" on the lock's
truth rather than on ours. Where ``/proc`` cannot answer (not Linux, hardened
``/proc``), the check degrades to today's pid-only behaviour and says so, in
the ledger (:data:`IDENTITY_UNVERIFIABLE_CODE`) and in
``StopResult.identity_verified`` / ``StatusReport.identity_verified``, rather
than refusing to stop the daemon.

This narrows the window to the microseconds between the ``/proc`` read and the
``kill``; it does not close it. ``os.pidfd_open`` would, and is **not
available on this interpreter** — so this is the Linux fact underneath it,
used directly.

Bounded stop, from both ends
----------------------------
:func:`stop` sends ``SIGTERM``, waits at most *timeout* for the lock to go
free, then escalates to ``SIGKILL`` and **records that it had to**
(:data:`STOP_ESCALATED_CODE`), then waits *kill_grace* more; a process that
survives even that is recorded as unconfirmed rather than reported stopped.
Inside the daemon, :class:`DaemonRunner` arms a watchdog thread the moment a
stop is requested: if the graceful path has not finished within
*shutdown_deadline* it writes what is unfinished to the ledger **first** and
then hard-exits with ``os._exit``. That is what bounds a target parked in a
blocking read — PEP 475 restarts an interrupted ``read``, so a signal alone can
never unpark one — and what stops a non-daemon worker thread from holding the
interpreter open. The watchdog polls plain booleans rather than waiting on a
``threading.Event``, so its bound does not depend on any lock a signal handler
might have interrupted.

Never raise, record instead (C3)
--------------------------------
No public function here raises for an environment problem: :func:`start`,
:func:`stop` and :func:`status` return frozen result objects carrying a
degradation ``code`` and a ``detail``, and every failure worth remembering is
appended to t4's :class:`~embodiment.daemon.state.DegradationLedger`. The CLI
verbs are the only layer that raises, and they raise ``CliError``.

No speech in a record
---------------------
Nothing this module writes to disk or returns to a caller carries the target's
output. **Every caught exception goes through**
:func:`embodiment.safe_reason.describe_exception`, never ``str(exc)`` — an
exception message is the *dependency's* text, and dependencies quote their
input back, so a store raising ``could not write {record}`` would put the
user's words in the ledger. What lands instead is the class name, the cause
chain, an ``errno`` name, the message's *length* and a fingerprint of it.
``tests/test_safe_reason.py``'s AST guard scans this module — it scans anything
that imports the sanitiser — so the rule survives the next edit rather than
this paragraph.

A child that dies at import leaves its traceback in ``daemon.err`` and
the result carries the *path* and the exit code, never the text. Thread names
and reasons are sanitised to ``[A-Za-z0-9._-]``; the embedded ``DaemonState``
snapshot is reduced to counts and paths, dropping the free-form
``last_write_error`` and ``ledger.last`` strings a reader can get from the
ledger itself. Thread names are not recorded at all — only a count and a
digest — because a name is chosen by the daemon application and a host that
names a worker after what it is working on would otherwise put that text
straight into a degradation record.

Platform
--------
POSIX only: ``fcntl.flock``, ``os.kill``, process sessions. The rig this
daemon is built for is Linux; there is no Windows fallback and pretending
otherwise would be a lie about the single-instance guarantee.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Optional

from embodiment.daemon.state import DaemonState, resolve_state_dir
from embodiment.safe_reason import describe_exception

# isort: off
from embodiment.daemon.lifecycle_constants import CHILD_EXITED_EARLY_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import DAEMON_EXIT_HARD  # noqa: F401
from embodiment.daemon.lifecycle_constants import DAEMON_EXIT_TARGET_FAILED  # noqa: F401
from embodiment.daemon.lifecycle_constants import DAEMON_EXIT_TARGET_UNAVAILABLE  # noqa: F401
from embodiment.daemon.lifecycle_constants import DAEMON_STDERR_NAME  # noqa: F401
from embodiment.daemon.lifecycle_constants import DEFAULT_KILL_GRACE  # noqa: F401
from embodiment.daemon.lifecycle_constants import DEFAULT_SHUTDOWN_DEADLINE  # noqa: F401
from embodiment.daemon.lifecycle_constants import DEFAULT_START_CONFIRM_TIMEOUT  # noqa: F401
from embodiment.daemon.lifecycle_constants import DEFAULT_STDERR_LOG_MAX_BYTES  # noqa: F401
from embodiment.daemon.lifecycle_constants import DEFAULT_STOP_TIMEOUT  # noqa: F401
from embodiment.daemon.lifecycle_constants import DEFAULT_TARGET  # noqa: F401
from embodiment.daemon.lifecycle_constants import ENV_SHUTDOWN_DEADLINE  # noqa: F401
from embodiment.daemon.lifecycle_constants import HARD_EXIT_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import IDENTITY_UNVERIFIABLE_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import NO_STATE_DIR_CODE, PIDFILE_NAME  # noqa: F401
from embodiment.daemon.lifecycle_constants import PIDFILE_SCHEMA, REFUSED_PID_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import SHUTDOWN_FAILED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import SIGNAL_FAILED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import STALE_PIDFILE_RECLAIMED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import START_BUSY_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import START_UNCONFIRMED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import STATE_DEAD_UNCLEAN, STATE_RUNNING  # noqa: F401
from embodiment.daemon.lifecycle_constants import STATE_STOPPED, STATE_UNAVAILABLE  # noqa: F401
from embodiment.daemon.lifecycle_constants import STDERR_LOG_TRUNCATED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import STOP_ESCALATED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import STOP_TARGET_CHANGED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import STOP_UNCONFIRMED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import TARGET_FAILED_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import TARGET_INVALID_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import TARGET_UNAVAILABLE_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import THREADS_LINGERING_CODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import _ACQUIRE_ATTEMPTS  # noqa: F401
from embodiment.daemon.lifecycle_constants import _ACQUIRE_RETRY_INTERVAL  # noqa: F401
from embodiment.daemon.lifecycle_constants import _LEDGER_TAIL, _MAX_PIDFILE_BYTES  # noqa: F401
from embodiment.daemon.lifecycle_constants import _MAX_TARGET_LEN, _MAX_TOKEN_LEN  # noqa: F401
from embodiment.daemon.lifecycle_constants import _POLL_INTERVAL, _PRIVATE_FILE_MODE  # noqa: F401
from embodiment.daemon.lifecycle_constants import _SAFE_TOKEN_RE  # noqa: F401
from embodiment.daemon.lifecycle_constants import _STARTTIME_INDEX_AFTER_COMM  # noqa: F401
from embodiment.daemon.lifecycle_constants import _TARGET_RE, _UNUSABLE_PREFIX  # noqa: F401
from embodiment.daemon.lifecycle_pidfile import PidFile, Runnable, _decode_record  # noqa: F401
from embodiment.daemon.lifecycle_pidfile import _parse_start_time, _probe_locked  # noqa: F401
from embodiment.daemon.lifecycle_pidfile import _process_start_time, _record_pid  # noqa: F401
from embodiment.daemon.lifecycle_pidfile import _safe_token, _signallable  # noqa: F401
from embodiment.daemon.lifecycle_pidfile import read_pid_record  # noqa: F401
from embodiment.daemon.lifecycle_target import _Candidate, _candidate_note, _classify  # noqa: F401
from embodiment.daemon.lifecycle_target import _identity_of, _live, _probe_candidate  # noqa: F401
from embodiment.daemon.lifecycle_target import _scan, _target_is_findable  # noqa: F401
from embodiment.daemon.lifecycle_target import _validate_target, resolve_target  # noqa: F401
from embodiment.daemon.lifecycle_status import StartResult, StatusReport, StopResult  # noqa: F401
from embodiment.daemon.lifecycle_status import _ledger_view, _report, status  # noqa: F401
from embodiment.daemon.lifecycle_start import _reclaim_other_candidates, start  # noqa: F401
from embodiment.daemon.lifecycle_spawn import _child_argv, _confirm, _open_stderr_log  # noqa: F401
from embodiment.daemon.lifecycle_spawn import _spawn  # noqa: F401
from embodiment.daemon.lifecycle_stop import _StopTarget, _TargetCheck  # noqa: F401
from embodiment.daemon.lifecycle_stop import _expected_start_time, _nothing_to_stop  # noqa: F401
from embodiment.daemon.lifecycle_stop import _reduced_state_snapshot, _signal_target  # noqa: F401
from embodiment.daemon.lifecycle_stop import _verify_target, _wait_for_release, stop  # noqa: F401
from embodiment.daemon.lifecycle_runner import DaemonRunner, _flush_stdio, run_daemon  # noqa: F401

# isort: on

__all__ = [
    "PIDFILE_NAME",
    "DAEMON_STDERR_NAME",
    "DEFAULT_TARGET",
    "PIDFILE_SCHEMA",
    "DEFAULT_SHUTDOWN_DEADLINE",
    "ENV_SHUTDOWN_DEADLINE",
    "DEFAULT_STOP_TIMEOUT",
    "DEFAULT_KILL_GRACE",
    "DEFAULT_START_CONFIRM_TIMEOUT",
    "DEFAULT_STDERR_LOG_MAX_BYTES",
    "STATE_RUNNING",
    "STATE_STOPPED",
    "STATE_DEAD_UNCLEAN",
    "STATE_UNAVAILABLE",
    "STALE_PIDFILE_RECLAIMED_CODE",
    "STOP_ESCALATED_CODE",
    "STOP_UNCONFIRMED_CODE",
    "STOP_TARGET_CHANGED_CODE",
    "IDENTITY_UNVERIFIABLE_CODE",
    "SIGNAL_FAILED_CODE",
    "REFUSED_PID_CODE",
    "HARD_EXIT_CODE",
    "THREADS_LINGERING_CODE",
    "TARGET_UNAVAILABLE_CODE",
    "TARGET_INVALID_CODE",
    "TARGET_FAILED_CODE",
    "SHUTDOWN_FAILED_CODE",
    "CHILD_EXITED_EARLY_CODE",
    "START_UNCONFIRMED_CODE",
    "START_BUSY_CODE",
    "NO_STATE_DIR_CODE",
    "STDERR_LOG_TRUNCATED_CODE",
    "DAEMON_EXIT_HARD",
    "DAEMON_EXIT_TARGET_UNAVAILABLE",
    "DAEMON_EXIT_TARGET_FAILED",
    "Runnable",
    "PidFile",
    "StartResult",
    "StopResult",
    "StatusReport",
    "DaemonRunner",
    "resolve_target",
    "run_daemon",
    "start",
    "stop",
    "status",
]


def _child_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="embodiment-daemon",
        description="Internal: the daemon child process. Use 'embodiment start'.",
    )
    parser.add_argument("--target", default=DEFAULT_TARGET)
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--pidfile-fd", type=int, default=-1)
    parser.add_argument("--shutdown-deadline", type=float, default=DEFAULT_SHUTDOWN_DEADLINE)
    return parser


def _child_main(argv: Optional[list[str]] = None) -> int:
    """Run inside the detached child. Never lets a traceback be the whole story."""
    args = _child_parser().parse_args(argv)
    directory = resolve_state_dir(args.state_dir)
    state = DaemonState(directory)
    pidfile: Optional[PidFile] = None
    if args.pidfile_fd >= 0:
        pidfile = PidFile.from_fd(directory / PIDFILE_NAME, args.pidfile_fd)

    # Exported BEFORE the target is built: the factory is where the app reads
    # it, and it is the one clock every shutdown budget in the child is
    # derived from (see ENV_SHUTDOWN_DEADLINE).
    os.environ[ENV_SHUTDOWN_DEADLINE] = repr(float(args.shutdown_deadline))

    factory, error = resolve_target(args.target)
    if factory is None:
        state.ledger.append(TARGET_UNAVAILABLE_CODE, error or "unresolvable target")
        _mark_child_failure(pidfile, state, DAEMON_EXIT_TARGET_UNAVAILABLE)
        return DAEMON_EXIT_TARGET_UNAVAILABLE

    try:
        runnable = factory()
    except Exception as exc:  # noqa: BLE001  # the target's own failure, recorded
        state.ledger.append(
            TARGET_FAILED_CODE, f"building the daemon target raised {describe_exception(exc)}"
        )
        _mark_child_failure(pidfile, state, DAEMON_EXIT_TARGET_FAILED)
        return DAEMON_EXIT_TARGET_FAILED

    if not callable(getattr(runnable, "run", None)):
        state.ledger.append(
            TARGET_FAILED_CODE, "the daemon target does not provide run(stop_event)"
        )
        _mark_child_failure(pidfile, state, DAEMON_EXIT_TARGET_FAILED)
        return DAEMON_EXIT_TARGET_FAILED

    # The record is taken to "running" inside the runner, once the signal
    # handlers and the watchdog are up — see DaemonRunner._mark_running.
    return run_daemon(
        runnable,
        state=state,
        pidfile=pidfile,
        target=args.target,
        shutdown_deadline=args.shutdown_deadline,
    )


def _mark_child_failure(pidfile: Optional[PidFile], state: DaemonState, code: int) -> None:
    """A child that never began running still leaves an honest record."""
    if pidfile is None:
        return
    record, _ = pidfile.read()
    base = dict(record or {})
    base.update(
        {
            "schema": PIDFILE_SCHEMA,
            "pid": os.getpid(),
            "state": "exited",
            "exit_code": code,
            "hard_exit": False,
            "unfinished_threads": 0,
            "stopped_at": time.time(),
            "daemon_state": _reduced_state_snapshot(state),
        }
    )
    pidfile.write(base)


if __name__ == "__main__":  # pragma: no cover - exercised by real child processes
    sys.exit(_child_main())
