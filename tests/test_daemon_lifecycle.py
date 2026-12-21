"""Tests for :mod:`embodiment.daemon.lifecycle` (plan task t5).

Organised around the task's three verbatim acceptance criteria:

1. double ``start`` is idempotent, ``stop`` returns within a bounded time with
   a reader thread parked in a blocking call, and ``status`` reports
   ``dead (unclean)`` with the last ledger entry against a stale pidfile
2. ``stop`` then ``start`` each complete in under 5 s in a test with fake
   components
3. ``teken cli doctor . --strict`` and ``tests/test_cli_introspection.py``
   pass with the three verbs registered (criterion 3 lives in
   ``tests/test_cli_lifecycle.py``, which is where the CLI surface is proved)

Real processes, never a mock of one
-----------------------------------
Criterion 1 names a *thread parked in a blocking call* and a *stale pidfile*.
Neither is provable against a fake: a mocked ``Popen`` cannot park on
``os.read``, and a mocked liveness check cannot prove pid reuse was handled.
So every lifecycle test here spawns a real detached child interpreter running
a fake target module written into ``tmp_path``, and every process is reaped by
the fixture even when an assertion fails.

Isolation
---------
Every test points ``EMBODIMENT_STATE_DIR`` at a ``tmp_path`` directory and
redirects ``tempfile`` — ``gettempdir``, the ``tempdir`` attribute **and**
``TMPDIR`` in the environment — so t4's deterministic per-uid fallback
directory (``<tempdir>/embodiment-state-<uid>``) resolves inside ``tmp_path``
in this process *and* in every spawned child. That directory is machine-global
and is where a real daemon lives; a test that writes into it is writing into
the operator's running system, and one that did left a stale 'running' pidfile
that every later ``embodiment status`` on the box read.
:class:`TestNoTestTouchesTheRealFallbackDir` holds that line.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from embodiment.daemon.lifecycle import (
    DEFAULT_KILL_GRACE,
    DEFAULT_SHUTDOWN_DEADLINE,
    DEFAULT_STOP_TIMEOUT,
    HARD_EXIT_CODE,
    PIDFILE_NAME,
    STALE_PIDFILE_RECLAIMED_CODE,
    STATE_DEAD_UNCLEAN,
    STATE_RUNNING,
    STATE_STOPPED,
    STATE_UNAVAILABLE,
    STOP_ESCALATED_CODE,
    PidFile,
    start,
    status,
    stop,
)
from embodiment.daemon.state import DaemonState, resolve_fallback_state_dir
from tests import _daemon_lifecycle_support as _support
from tests._daemon_lifecycle_support import (  # noqa: F401  (re-exported for other tests)
    BROKEN_TARGET,
    DEAF_TARGET,
    IDLE_TARGET,
    MISSING_TARGET,
    PARKED_TARGET,
    REAL_FALLBACK_DIR,
    _dead_pid,
    _is_gone,
    _ledger_codes,
    _NullRunnable,
    _Recorder,
    _snapshot,
    _stat_line,
    _wait_gone,
)

_isolated_state = _support._isolated_state
_never_spawn_the_real_daemon = _support._never_spawn_the_real_daemon
make_target = _support.make_target
reaper = _support.reaper
state_dir = _support.state_dir


# ── criterion 1a: double start is idempotent ─────────────────────────────────


class TestDoubleStartIsIdempotent:
    def test_second_start_finds_the_first_and_starts_nothing(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_a", IDLE_TARGET)
        first = start(target, state_dir=state_dir, env=env)
        reaper.append(first.pid or 0)
        assert first.started is True
        assert first.pid
        assert first.pid > 0

        second = start(target, state_dir=state_dir, env=env)
        assert second.started is False
        assert second.already_running is True
        assert second.pid == first.pid

        # And exactly one process exists: the pidfile still names the first.
        assert status(state_dir=state_dir).pid == first.pid
        stop(state_dir=state_dir)

    def test_the_pidfile_lock_is_exclusive_not_merely_a_number(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """A second acquirer must LOSE the lock, not merely read a pid.

        The number-in-a-file design passes the idempotence test above and still
        lets two daemons win a race. This asserts the lock itself.
        """
        target, env = make_target("idle_b", IDLE_TARGET)
        result = start(target, state_dir=state_dir, env=env)
        reaper.append(result.pid or 0)
        pidfile = PidFile(state_dir / PIDFILE_NAME)
        try:
            assert pidfile.acquire() is False
        finally:
            pidfile.close()
        stop(state_dir=state_dir)

    def test_a_stale_pidfile_is_reclaimed_with_a_recorded_degradation(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        DaemonState(state_dir)
        dead = _dead_pid()
        (state_dir / PIDFILE_NAME).write_text(
            json.dumps({"schema": 1, "pid": dead, "state": "running", "token": "abc"}),
            encoding="utf-8",
        )
        target, env = make_target("idle_c", IDLE_TARGET)
        result = start(target, state_dir=state_dir, env=env)
        reaper.append(result.pid or 0)
        assert result.started is True
        assert result.reclaimed_stale_pid == dead
        assert STALE_PIDFILE_RECLAIMED_CODE in _ledger_codes(state_dir)
        stop(state_dir=state_dir)


# ── criterion 1b: bounded stop with a parked reader thread ───────────────────


class TestStopIsBounded:
    def test_stop_returns_within_the_bound_with_a_reader_thread_parked(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """Criterion 1: the process dies even though two threads cannot be woken."""
        target, env = make_target("parked", PARKED_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        assert started.started is True

        began = time.monotonic()
        result = stop(state_dir=state_dir)
        elapsed = time.monotonic() - began

        assert result.was_running is True
        assert result.stopped is True
        assert result.confirmed is True
        assert elapsed < DEFAULT_STOP_TIMEOUT + DEFAULT_KILL_GRACE
        assert _wait_gone(started.pid or 0)
        # The daemon's own watchdog ended it, not SIGKILL from outside.
        assert result.escalated is False
        assert HARD_EXIT_CODE in _ledger_codes(state_dir)

    def test_stop_escalates_to_sigkill_and_records_it(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("deaf", DEAF_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        result = stop(state_dir=state_dir, timeout=0.5, kill_grace=1.0)
        assert result.escalated is True
        assert result.confirmed is True
        assert _wait_gone(started.pid or 0)
        assert STOP_ESCALATED_CODE in _ledger_codes(state_dir)

    def test_stop_on_nothing_is_not_an_error(self, state_dir: Path) -> None:
        DaemonState(state_dir)
        result = stop(state_dir=state_dir)
        assert result.was_running is False
        assert result.stopped is False
        assert result.code is None

    def test_the_default_bounds_add_up_to_under_five_seconds(self) -> None:
        """Criterion 2's budget, asserted on the constants themselves."""
        assert DEFAULT_SHUTDOWN_DEADLINE < DEFAULT_STOP_TIMEOUT
        assert DEFAULT_STOP_TIMEOUT + DEFAULT_KILL_GRACE < 5.0


# ── criterion 1c: status tells the truth about an unclean death ──────────────


class TestStatusTellsTheTruth:
    def test_status_reports_dead_unclean_with_the_last_ledger_entry(self, state_dir: Path) -> None:
        state = DaemonState(state_dir)
        state.ledger.append("lifecycle-test-marker", "the last thing that happened")
        (state_dir / PIDFILE_NAME).write_text(
            json.dumps(
                {"schema": 1, "pid": _dead_pid(), "state": "running", "token": "t"},
            ),
            encoding="utf-8",
        )
        report = status(state_dir=state_dir)
        assert report.state == STATE_DEAD_UNCLEAN
        assert report.ledger["last"]["code"] == "lifecycle-test-marker"
        assert report.ledger["count"] >= 1

    def test_a_running_daemon_reads_as_running(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_d", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        report = status(state_dir=state_dir)
        assert report.state == STATE_RUNNING
        assert report.pid == started.pid
        assert report.target == target
        stop(state_dir=state_dir)

    def test_a_cleanly_stopped_daemon_reads_as_stopped_not_dead(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """The whole point of the clean-exit marker: a deliberate stop is not a death."""
        target, env = make_target("idle_e", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        stop(state_dir=state_dir)
        report = status(state_dir=state_dir)
        assert report.state == STATE_STOPPED
        assert report.exit_code == 0
        assert report.hard_exit is False

    def test_a_missing_state_dir_is_state_unavailable(self, state_dir: Path) -> None:
        assert not state_dir.exists()
        assert status(state_dir=state_dir).state == STATE_UNAVAILABLE

    def test_an_empty_state_dir_is_stopped(self, state_dir: Path) -> None:
        DaemonState(state_dir)
        assert status(state_dir=state_dir).state == STATE_STOPPED

    def test_an_unreadable_state_dir_is_state_unavailable(self, state_dir: Path) -> None:
        DaemonState(state_dir)
        os.chmod(state_dir, 0o000)
        try:
            report = status(state_dir=state_dir)
        finally:
            os.chmod(state_dir, 0o700)
        assert report.state == STATE_UNAVAILABLE
        assert report.detail

    def test_status_writes_nothing(self, state_dir: Path) -> None:
        DaemonState(state_dir)
        before = sorted((p.name, p.stat().st_mtime_ns) for p in state_dir.iterdir())
        status(state_dir=state_dir)
        status(state_dir=state_dir)
        after = sorted((p.name, p.stat().st_mtime_ns) for p in state_dir.iterdir())
        assert before == after

    def test_status_surfaces_the_daemons_own_write_error_counts(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """``DaemonState.status()``'s counters, carried across the process boundary."""
        target, env = make_target("idle_f", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        report = status(state_dir=state_dir)
        snapshot = report.daemon_state
        assert snapshot is not None
        assert snapshot["operational_log"]["write_error_count"] == 0
        assert snapshot["ledger"]["write_error_count"] == 0
        stop(state_dir=state_dir)


# ── finding a daemon that fell back (t4's candidate_state_dirs) ──────────────


class TestFindsAFallenBackDaemon:
    def test_status_looks_in_every_candidate_dir(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        fallback = resolve_fallback_state_dir()
        target, env = make_target("idle_g", IDLE_TARGET)
        started = start(target, state_dir=fallback, env=env)
        reaper.append(started.pid or 0)
        # The preferred dir (state_dir) holds nothing; the reader must look on.
        report = status(state_dir=state_dir)
        assert report.state == STATE_RUNNING
        assert report.pid == started.pid
        assert report.state_dir == str(fallback.resolve())
        stop(state_dir=state_dir)
        assert _wait_gone(started.pid or 0)

    def test_stop_looks_in_every_candidate_dir(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        fallback = resolve_fallback_state_dir()
        target, env = make_target("idle_h", IDLE_TARGET)
        started = start(target, state_dir=fallback, env=env)
        reaper.append(started.pid or 0)
        result = stop(state_dir=state_dir)
        assert result.was_running is True
        assert result.pid == started.pid
        assert _wait_gone(started.pid or 0)
