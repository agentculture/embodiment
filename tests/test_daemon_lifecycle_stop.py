"""Part of the tests in ``test_daemon_lifecycle.py``: stop and candidates."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import embodiment.daemon.lifecycle as lifecycle_mod
import embodiment.daemon.lifecycle.stop_cmd as stop_cmd_mod
from embodiment.daemon.lifecycle import (
    IDENTITY_UNVERIFIABLE_CODE,
    PIDFILE_NAME,
    SIGNAL_FAILED_CODE,
    STALE_PIDFILE_RECLAIMED_CODE,
    STATE_DEAD_UNCLEAN,
    STATE_RUNNING,
    STATE_STOPPED,
    STATE_UNAVAILABLE,
    STOP_ESCALATED_CODE,
    STOP_TARGET_CHANGED_CODE,
    STOP_UNCONFIRMED_CODE,
    PidFile,
    start,
    status,
    stop,
)
from embodiment.daemon.state import DaemonState, resolve_fallback_state_dir
from tests import _daemon_lifecycle_support as _support
from tests._daemon_lifecycle_support import IDLE_TARGET, _dead_pid, _ledger_codes, _stat_line

_isolated_state = _support._isolated_state
_never_spawn_the_real_daemon = _support._never_spawn_the_real_daemon
make_target = _support.make_target
reaper = _support.reaper
state_dir = _support.state_dir


class TestStopSignalsOnlyTheDaemonItFound:
    """A pid is not an identity. ``(pid, process start time)`` is.

    ``stop`` evaluated liveness once, read the pid, and then signalled it. If
    the daemon dies in the gap and the kernel recycles pid N to another
    same-user process, that stranger gets the SIGTERM — and later the SIGKILL.
    ``_signallable`` (pid<=1 / self / parent) and an ``EPERM`` from the kernel
    do not cover it, because the stranger is ours to signal.

    ``os.pidfd_open`` would close the window outright and is **not available on
    this interpreter**, so the fix is the Linux fact underneath it: a process's
    start time (``/proc/<pid>/stat`` field 22) is fixed for its life, so a
    recycled pid can never match the one recorded for the daemon.
    """

    def test_a_live_daemons_start_time_is_recorded_and_matches_proc(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_ident", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        record = json.loads((state_dir / PIDFILE_NAME).read_text(encoding="utf-8"))
        assert isinstance(record["start_time"], int)
        assert record["start_time"] > 0
        assert record["start_time"] == lifecycle_mod._process_start_time(started.pid)
        assert stop(state_dir=state_dir).identity_verified is True

    def test_stop_refuses_to_signal_a_pid_whose_start_time_does_not_match(
        self, state_dir: Path
    ) -> None:
        """The recycled-pid case, with a real live stranger standing in for it.

        The lock is held (so ``stop`` believes a daemon is there) and the
        record names a **real, running, same-user process** — but with a start
        time that is not its own, exactly as a recycled pid would look. The
        stranger must survive.
        """
        stranger = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        DaemonState(state_dir)
        holder = PidFile(state_dir / PIDFILE_NAME)
        assert holder.acquire() is True
        try:
            real_start = lifecycle_mod._process_start_time(stranger.pid)
            assert real_start is not None
            holder.write(
                {
                    "schema": 1,
                    "pid": stranger.pid,
                    "state": "running",
                    "start_time": real_start + 1000,
                }
            )
            result = stop(state_dir=state_dir, timeout=0.2, kill_grace=0.2)
        finally:
            holder.close()
        assert stranger.poll() is None, "stop signalled a process that was not the daemon"
        stranger.kill()
        stranger.wait(timeout=10)

        assert result.stopped is False
        assert result.identity_verified is False
        assert STOP_TARGET_CHANGED_CODE in _ledger_codes(state_dir)

    def _hold_lock_for_a_stranger(self, state_dir: Path, stranger: subprocess.Popen) -> PidFile:
        DaemonState(state_dir)
        holder = PidFile(state_dir / PIDFILE_NAME)
        assert holder.acquire() is True
        real_start = lifecycle_mod._process_start_time(stranger.pid)
        assert real_start is not None
        holder.write(
            {"schema": 1, "pid": stranger.pid, "state": "running", "start_time": real_start}
        )
        return holder

    def test_a_signal_the_kernel_refuses_is_a_named_failure_not_a_traceback(
        self, state_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Pinned before ``stop``'s signalling closure moved to a helper: an
        ``OSError`` from ``os.kill`` records ``SIGNAL_FAILED_CODE``, returns
        ``stopped=False`` with that code, and does not escalate."""
        stranger = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        signals: list[int] = []

        def refuse(pid: int, sig: int) -> None:
            signals.append(sig)
            raise PermissionError(1, "Operation not permitted")

        holder = self._hold_lock_for_a_stranger(state_dir, stranger)
        try:
            monkeypatch.setattr(lifecycle_mod.os, "kill", refuse)
            result = stop(state_dir=state_dir, timeout=0.2, kill_grace=0.2)
        finally:
            monkeypatch.undo()
            holder.close()
            stranger.kill()
            stranger.wait(timeout=10)

        assert signals == [signal.SIGTERM]
        assert (result.stopped, result.was_running, result.escalated) == (False, True, False)
        assert result.code == SIGNAL_FAILED_CODE
        assert result.pid == stranger.pid
        assert result.identity_verified is True
        assert "Operation not permitted" not in result.detail
        assert _ledger_codes(state_dir) == [SIGNAL_FAILED_CODE]

    def test_a_lock_released_before_the_signal_is_not_a_changed_target(
        self, state_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``lock-released`` is the one unsafe reason that records nothing:
        the daemon left on its own. With the lock still held by this test,
        ``stop`` then waits out both bounds and reports ``unconfirmed``."""
        stranger = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        holder = self._hold_lock_for_a_stranger(state_dir, stranger)
        try:
            monkeypatch.setattr(
                stop_cmd_mod,
                "_verify_target",
                lambda *_a: lifecycle_mod._TargetCheck(False, None, "lock-released"),
            )
            result = stop(state_dir=state_dir, timeout=0.2, kill_grace=0.2)
        finally:
            holder.close()
        assert stranger.poll() is None, "stop signalled a process it had not re-verified"
        stranger.kill()
        stranger.wait(timeout=10)

        assert (result.stopped, result.was_running, result.escalated) == (False, True, True)
        assert result.confirmed is False
        assert result.code == STOP_UNCONFIRMED_CODE
        assert result.identity_verified is None
        assert _ledger_codes(state_dir) == [STOP_ESCALATED_CODE, STOP_UNCONFIRMED_CODE]

    def test_an_unreadable_proc_degrades_and_says_so(
        self, state_dir: Path, make_target, reaper: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Non-Linux, or a hardened /proc: keep working, report that it is unverified."""
        target, env = make_target("idle_noproc", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        monkeypatch.setattr(stop_cmd_mod, "_process_start_time", lambda pid: None)
        # The record still carries a start time, which cannot be checked now.
        result = stop(state_dir=state_dir)
        assert result.stopped is True
        assert result.identity_verified is None
        assert IDENTITY_UNVERIFIABLE_CODE in _ledger_codes(state_dir)

    def test_status_reports_whether_a_running_daemons_identity_checks_out(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_statident", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        assert status(state_dir=state_dir).identity_verified is True
        stop(state_dir=state_dir)
        assert status(state_dir=state_dir).identity_verified is None

    @pytest.mark.parametrize(
        "comm",
        [
            "python3",
            # A comm containing spaces AND parens — the reason the parse must
            # split after the LAST ')' rather than on whitespace. A process can
            # set this to almost anything, so it is untrusted input.
            "weird ) ( name",
            "",
            ") S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 99999",
        ],
    )
    def test_the_start_time_parser_survives_a_hostile_comm(self, comm: str) -> None:
        assert lifecycle_mod._parse_start_time(_stat_line(comm, 4242)) == 4242

    @pytest.mark.parametrize(
        "line",
        [
            "",
            "no parens here at all",
            "7 (short) S 1 2 3",
            "7 (x) S " + " ".join(["notanumber"] * 25),
            "7 (x) S " + " ".join(["1"] * 25).replace("1", "9.5"),
        ],
    )
    def test_an_unparseable_stat_line_is_absent_not_a_guess(self, line: str) -> None:
        assert lifecycle_mod._parse_start_time(line) is None

    def test_the_parser_agrees_with_proc_for_a_real_process(self) -> None:
        """A test of the test: the synthetic lines above must match reality."""
        raw = Path(f"/proc/{os.getpid()}/stat").read_text(encoding="utf-8")
        assert lifecycle_mod._parse_start_time(raw) == lifecycle_mod._process_start_time(
            os.getpid()
        )
        assert lifecycle_mod._process_start_time(os.getpid()) > 0


class TestCandidatePrecedence:
    """A corpse in one candidate dir must never speak for the dir the user named.

    Searching ``candidate_state_dirs()`` exists to **find a live daemon** that
    fell back during bootstrap. Letting a dead record in the machine-wide
    fallback win the headline made ``embodiment status --state-dir <brand new
    empty dir>`` report ``dead (unclean)`` on a healthy machine — and nothing
    ever cleared it, because a later ``start`` succeeds in the primary dir and
    leaves the corpse where it is. The rule: a **live lock anywhere** wins; with
    nothing live, the **primary** dir's own state is the headline; another
    candidate's record is a secondary note.
    """

    @staticmethod
    def _plant_corpse(directory: Path, pid: int) -> None:
        DaemonState(directory)
        (directory / PIDFILE_NAME).write_text(
            json.dumps(
                {"schema": 1, "pid": pid, "state": "running", "target": "ghost:main"},
            ),
            encoding="utf-8",
        )

    def test_a_corpse_in_the_fallback_does_not_speak_for_a_clean_primary(
        self, state_dir: Path
    ) -> None:
        self._plant_corpse(resolve_fallback_state_dir(), _dead_pid())
        DaemonState(state_dir)
        report = status(state_dir=state_dir)
        assert report.state == STATE_STOPPED
        assert report.state_dir == str(state_dir.resolve())
        assert report.pid is None

    def test_a_corpse_in_the_fallback_is_reported_as_a_secondary_note(
        self, state_dir: Path
    ) -> None:
        dead = _dead_pid()
        fallback = resolve_fallback_state_dir()
        self._plant_corpse(fallback, dead)
        DaemonState(state_dir)
        notes = status(state_dir=state_dir).other_candidates
        assert [n["state_dir"] for n in notes] == [str(fallback)]
        assert notes[0]["state"] == STATE_DEAD_UNCLEAN
        assert notes[0]["pid"] == dead

    def test_a_never_started_primary_is_not_made_dead_by_a_corpse_elsewhere(
        self, state_dir: Path
    ) -> None:
        self._plant_corpse(resolve_fallback_state_dir(), _dead_pid())
        assert not state_dir.exists()
        report = status(state_dir=state_dir)
        assert report.state == STATE_UNAVAILABLE
        assert report.other_candidates

    def test_a_live_daemon_in_the_fallback_still_wins_the_headline(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """(a) of the rule: liveness anywhere beats the primary's own state."""
        fallback = resolve_fallback_state_dir()
        target, env = make_target("idle_prec", IDLE_TARGET)
        started = start(target, state_dir=fallback, env=env)
        reaper.append(started.pid or 0)
        DaemonState(state_dir)
        report = status(state_dir=state_dir)
        assert report.state == STATE_RUNNING
        assert report.state_dir == str(fallback.resolve())
        assert report.pid == started.pid
        stop(state_dir=state_dir)

    def test_start_reclaims_a_corpse_in_another_candidate_dir(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        dead = _dead_pid()
        fallback = resolve_fallback_state_dir()
        self._plant_corpse(fallback, dead)
        target, env = make_target("idle_reclaim", IDLE_TARGET)
        result = start(target, state_dir=state_dir, env=env)
        reaper.append(result.pid or 0)
        assert result.started is True
        assert str(fallback) in result.reclaimed_elsewhere
        assert STALE_PIDFILE_RECLAIMED_CODE in _ledger_codes(fallback)
        # And the corpse no longer reads as a death anywhere.
        report = status(state_dir=state_dir)
        assert report.state == STATE_RUNNING
        assert all(n["state"] != STATE_DEAD_UNCLEAN for n in report.other_candidates)
        stop(state_dir=state_dir)

    def test_stop_names_the_primary_dir_when_nothing_is_running(self, state_dir: Path) -> None:
        self._plant_corpse(resolve_fallback_state_dir(), _dead_pid())
        DaemonState(state_dir)
        result = stop(state_dir=state_dir)
        assert result.was_running is False
        assert result.state_dir == str(state_dir.resolve())
