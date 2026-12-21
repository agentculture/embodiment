"""Part of the tests in ``test_daemon_lifecycle.py``: attacks and daemonisation."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path

import pytest

import embodiment.daemon.lifecycle as lifecycle_mod
from embodiment.daemon.lifecycle import (
    DAEMON_STDERR_NAME,
    PIDFILE_NAME,
    REFUSED_PID_CODE,
    STATE_DEAD_UNCLEAN,
    STATE_RUNNING,
    STATE_STOPPED,
    STATE_UNAVAILABLE,
    THREADS_LINGERING_CODE,
    PidFile,
    run_daemon,
    start,
    status,
    stop,
)
from embodiment.daemon.state import LEDGER_FILENAME, DaemonState
from tests import _daemon_lifecycle_support as _support
from tests._daemon_lifecycle_support import IDLE_TARGET, REAL_FALLBACK_DIR, _Recorder, _snapshot

_isolated_state = _support._isolated_state
_never_spawn_the_real_daemon = _support._never_spawn_the_real_daemon
make_target = _support.make_target
reaper = _support.reaper
state_dir = _support.state_dir


class TestNoTestTouchesTheRealFallbackDir:
    """The machine-wide fallback dir is where a REAL daemon lives. Stay out of it.

    A test that forces ``DaemonState`` to fall back writes into
    ``<tempdir>/embodiment-state-<uid>`` unless ``tempfile`` is repointed for
    this process *and* for spawned children. That happened: an attack run left
    a stale 'running' pidfile there, and every later ``embodiment status`` on
    this machine read it.
    """

    def test_forcing_a_fallback_never_touches_the_machine_wide_dir(
        self, tmp_path: Path, make_target, reaper: list[int]
    ) -> None:
        before = _snapshot(REAL_FALLBACK_DIR)
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        target, env = make_target("idle_fallback", IDLE_TARGET)
        result = start(target, state_dir=blocker / "state", env=env)
        reaper.append(result.pid or 0)
        try:
            # It really did fall back — otherwise this test proves nothing.
            assert result.state_dir is not None
            assert str(blocker) not in result.state_dir
            assert str(tmp_path) in result.state_dir
        finally:
            stop(state_dir=blocker / "state")
        assert _snapshot(REAL_FALLBACK_DIR) == before

    def test_the_daemon_child_inherits_this_processs_environment(
        self, tmp_path: Path, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """A child that loses TMPDIR computes the wrong fallback dir."""
        reporter = (
            "import os\n"
            "class App:\n"
            "    def run(self, stop_event):\n"
            "        import pathlib\n"
            "        pathlib.Path(os.environ['EMBODIMENT_STATE_DIR'], 'seen-tmpdir').write_text(\n"
            "            os.environ.get('TMPDIR', '<unset>'))\n"
            "        stop_event.wait()\n"
            "        return 0\n"
            "\n"
            "def main():\n"
            "    return App()\n"
        )
        target, env = make_target("tmpdir_reporter", reporter)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        deadline = time.monotonic() + 5.0
        seen = state_dir / "seen-tmpdir"
        while not seen.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert seen.read_text(encoding="utf-8") == str(tmp_path / "tmp")
        stop(state_dir=state_dir)


class TestDefectsFoundByAttackingTheModule:
    """Three defects the adversarial pass found. Each keeps a test so it stays fixed."""

    def test_a_thread_name_never_reaches_a_record(self, state_dir: Path) -> None:
        """A marker planted in a thread name came back out of the ledger verbatim.

        ``_safe_token`` restricts the charset, which does nothing to a marker
        that is already alphanumeric — and a thread's name is chosen by the
        daemon *application*, so it can carry whatever the host put there. Only
        a count and a digest may be recorded.
        """
        marker = "MARKER-a91f4c-what-the-user-said"
        state = DaemonState(state_dir)
        exiter = _Recorder()
        release = threading.Event()

        class App:
            def run(self, stop_event: threading.Event) -> int:
                threading.Thread(target=release.wait, daemon=False, name=marker).start()
                return 0

        try:
            app = App()
            with pytest.raises(SystemExit):
                run_daemon(app, state=state, exit_process=exiter, install_signal_handlers=False)
        finally:
            release.set()
        ledger_text = (state_dir / LEDGER_FILENAME).read_text(encoding="utf-8")
        assert THREADS_LINGERING_CODE in ledger_text
        assert marker not in ledger_text
        assert "digest" in ledger_text

    @pytest.mark.parametrize("blank", ["", "   ", "\t"])
    def test_a_blank_state_dir_override_is_refused_not_resolved_to_the_cwd(
        self, blank: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``Path("")`` resolves to the CWD, which could be a git checkout.

        Silently claiming a pidfile in whatever directory the operator happened
        to be standing in is exactly the cwd-dependence t4's state directory
        exists to prevent ("Privacy of the room").
        """
        monkeypatch.chdir(tmp_path)
        assert status(state_dir=blank).state == STATE_UNAVAILABLE
        result = start("idle:main", state_dir=blank)
        assert result.started is False
        assert stop(state_dir=blank).was_running is False
        assert not (tmp_path / PIDFILE_NAME).exists()

    def test_an_unusable_state_dir_path_never_raises(self, state_dir: Path) -> None:
        """``Path.is_dir()`` raises ``ENAMETOOLONG`` — it does not swallow every OSError."""
        too_long = "/tmp/" + "a" * 10_000  # nosec B108 - never created; it cannot be
        assert status(state_dir=too_long).state == STATE_UNAVAILABLE
        assert status(state_dir=too_long).detail
        assert start("idle:main", state_dir=too_long).started is False
        assert stop(state_dir=too_long).was_running is False


# ── the daemonisation contract ───────────────────────────────────────────────


class TestDaemonisation:
    def test_the_child_is_in_its_own_session_and_survives_the_parent_group(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_sess", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        assert os.getsid(started.pid or 0) != os.getsid(0)
        stop(state_dir=state_dir)

    def test_child_stdio_is_detached_and_stderr_lands_in_the_log(
        self, state_dir: Path, make_target, reaper: list[int], capfd: pytest.CaptureFixture[str]
    ) -> None:
        noisy = IDLE_TARGET.replace(
            "    def run(self, stop_event):",
            "    def run(self, stop_event):\n"
            "        import sys\n"
            "        print('DAEMON-NOISE-STDERR', file=sys.stderr, flush=True)\n"
            "        print('DAEMON-NOISE-STDOUT', flush=True)\n"
            "        assert sys.stdin.read() == ''\n",
        )
        target, env = make_target("noisy", noisy)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        time.sleep(0.4)
        log = (state_dir / DAEMON_STDERR_NAME).read_text(encoding="utf-8")
        assert "DAEMON-NOISE-STDERR" in log
        assert "DAEMON-NOISE-STDOUT" in log
        captured = capfd.readouterr()
        assert "DAEMON-NOISE" not in captured.out + captured.err
        stop(state_dir=state_dir)

    def test_the_pidfile_and_the_stderr_log_are_private(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_priv", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        for name in (PIDFILE_NAME, DAEMON_STDERR_NAME):
            mode = stat.S_IMODE((state_dir / name).stat().st_mode)
            assert mode == 0o600, f"{name} is {oct(mode)}"
        stop(state_dir=state_dir)


# ── attacks on the records ───────────────────────────────────────────────────


class TestHostileInput:
    @pytest.mark.parametrize(
        "content",
        [
            "",
            "not json at all",
            "{",
            '{"pid": "not-an-int"}',
            '{"pid": -1}',
            '{"pid": 0}',
            '{"pid": 1}',
            "[]",
            '"a string"',
            '{"pid": 99999999999999999999}',
            '{"pid": 42, "state": "\\u0000running"}',
            "\x00\x01\x02",
        ],
    )
    def test_a_corrupt_pidfile_never_raises_and_never_reports_running(
        self, state_dir: Path, content: str
    ) -> None:
        DaemonState(state_dir)
        (state_dir / PIDFILE_NAME).write_text(content, encoding="utf-8", errors="surrogateescape")
        report = status(state_dir=state_dir)
        assert report.state in (STATE_STOPPED, STATE_DEAD_UNCLEAN, STATE_UNAVAILABLE)
        result = stop(state_dir=state_dir)
        assert result.was_running is False

    def test_a_huge_pidfile_is_refused_rather_than_read(self, state_dir: Path) -> None:
        DaemonState(state_dir)
        (state_dir / PIDFILE_NAME).write_text("x" * 200_000, encoding="utf-8")
        report = status(state_dir=state_dir)
        assert report.state != STATE_RUNNING
        assert report.detail

    @pytest.mark.parametrize("hostile", ["init", "self", "parent"])
    def test_stop_refuses_to_signal_init_or_itself(self, state_dir: Path, hostile: str) -> None:
        """A live lock naming a pid we must never signal is refused, not obeyed.

        The lock is what proves liveness, so a pidfile whose *content* was
        tampered with while something really does hold the lock is the one case
        where ``stop`` could be talked into killing pid 1 — or pytest.
        """
        DaemonState(state_dir)
        pid = {"init": 1, "self": os.getpid(), "parent": os.getppid()}[hostile]
        holder = PidFile(state_dir / PIDFILE_NAME)
        assert holder.acquire() is True
        try:
            holder.write({"schema": 1, "pid": pid, "state": "running"})
            result = stop(state_dir=state_dir)
        finally:
            holder.close()
        assert result.stopped is False, f"stop would have signalled pid {pid}"
        assert result.code == REFUSED_PID_CODE

    def test_no_record_carries_the_targets_output(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """Lesson 5: plant a marker and scan every record this module writes."""
        marker = "MARKER-7f3a9c-SECRET-SPEECH"
        noisy = IDLE_TARGET.replace(
            "    def run(self, stop_event):",
            "    def run(self, stop_event):\n"
            f"        import sys; print({marker!r}, file=sys.stderr, flush=True)\n",
        )
        target, env = make_target("marked", noisy)
        started = start(target, state_dir=state_dir, env=dict(env, MARKER_ENV=marker))
        reaper.append(started.pid or 0)
        time.sleep(0.4)
        report = stop(state_dir=state_dir)
        for name in (PIDFILE_NAME, LEDGER_FILENAME, "embodiment.log"):
            path = state_dir / name
            if path.exists():
                assert marker not in path.read_text(encoding="utf-8"), name
        assert marker not in json.dumps(report.to_dict())
        assert marker not in json.dumps(status(state_dir=state_dir).to_dict())

    def test_results_are_json_serialisable(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_json", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        for payload in (started.to_dict(), status(state_dir=state_dir).to_dict()):
            assert isinstance(json.loads(json.dumps(payload)), dict)
        assert isinstance(json.loads(json.dumps(stop(state_dir=state_dir).to_dict())), dict)

    def test_start_never_raises_when_the_state_dir_cannot_be_created(self, tmp_path: Path) -> None:
        blocked = tmp_path / "blocked"
        blocked.mkdir()
        os.chmod(blocked, 0o500)
        try:
            result = start("no_such_target_module:main", state_dir=blocked / "nested" / "state")
        finally:
            os.chmod(blocked, 0o700)
        assert result.started is False
        assert result.detail

    def test_repeated_status_is_stable_and_cheap(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        """The same call a dashboard makes every second, a thousand times."""
        target, env = make_target("idle_hot", IDLE_TARGET)
        started = start(target, state_dir=state_dir, env=env)
        reaper.append(started.pid or 0)
        states = {status(state_dir=state_dir).state for _ in range(1000)}
        assert states == {STATE_RUNNING}
        stop(state_dir=state_dir)


def test_module_exports_what_it_advertises() -> None:
    for name in lifecycle_mod.__all__:
        assert hasattr(lifecycle_mod, name), name


def test_every_degradation_code_is_prefixed_with_the_module_name() -> None:
    codes = [
        value
        for name, value in vars(lifecycle_mod).items()
        if name.endswith("_CODE") and isinstance(value, str)
    ]
    assert codes
    assert all(code.startswith("lifecycle-") for code in codes)


def test_state_names_are_the_four_the_task_names() -> None:
    assert {STATE_RUNNING, STATE_STOPPED, STATE_DEAD_UNCLEAN, STATE_UNAVAILABLE} == {
        "running",
        "stopped",
        "dead (unclean)",
        "state unavailable",
    }
