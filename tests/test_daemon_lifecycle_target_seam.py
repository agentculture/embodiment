"""Part of the tests in ``test_daemon_lifecycle.py``: target seam."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from embodiment.daemon.lifecycle import (
    CHILD_EXITED_EARLY_CODE,
    DEFAULT_TARGET,
    HARD_EXIT_CODE,
    PIDFILE_NAME,
    TARGET_UNAVAILABLE_CODE,
    THREADS_LINGERING_CODE,
    DaemonRunner,
    resolve_target,
    run_daemon,
    start,
    stop,
)
from embodiment.daemon.state import LEDGER_FILENAME, DaemonState
from tests import _daemon_lifecycle_support as _support
from tests._daemon_lifecycle_support import (
    BROKEN_TARGET,
    IDLE_TARGET,
    MISSING_TARGET,
    _ledger_codes,
    _Recorder,
)

_isolated_state = _support._isolated_state
_never_spawn_the_real_daemon = _support._never_spawn_the_real_daemon
make_target = _support.make_target
reaper = _support.reaper
state_dir = _support.state_dir


# ── criterion 2: stop then start each under 5 s ──────────────────────────────


class TestFiveSecondBudget:
    def test_stop_then_start_each_complete_under_five_seconds(
        self, state_dir: Path, make_target, reaper: list[int]
    ) -> None:
        target, env = make_target("idle_budget", IDLE_TARGET)
        first = start(target, state_dir=state_dir, env=env)
        reaper.append(first.pid or 0)
        assert first.started is True

        began = time.monotonic()
        stopped = stop(state_dir=state_dir)
        stop_elapsed = time.monotonic() - began
        assert stopped.stopped is True

        began = time.monotonic()
        second = start(target, state_dir=state_dir, env=env)
        start_elapsed = time.monotonic() - began
        reaper.append(second.pid or 0)
        assert second.started is True

        assert stop_elapsed < 5.0, f"stop took {stop_elapsed:.2f}s"
        assert start_elapsed < 5.0, f"start took {start_elapsed:.2f}s"
        stop(state_dir=state_dir)


# ── the target seam (what t15 plugs into) ────────────────────────────────────


class TestTheTargetSeam:
    def test_the_default_target_names_the_daemon_app(self) -> None:
        """The seam t15 plugs into. It is now built, which is why no test uses it."""
        assert DEFAULT_TARGET == "embodiment.daemon.app:main"

    def test_start_fails_cleanly_when_the_target_module_does_not_exist(
        self, state_dir: Path
    ) -> None:
        """This used to point at the default target, and must never again.

        ``embodiment.daemon.app`` did not exist when this was written, so
        ``start()`` with no target was a safe way to exercise the
        target-unavailable path. t15 built it, and the test silently became
        one that launched a **real detached daemon on every suite run and
        never stopped it**. The intent — a missing target is a clean,
        pidfile-free refusal — is kept by naming a module that genuinely does
        not exist; :data:`MISSING_TARGET` is that module, and
        ``_never_spawn_the_real_daemon`` makes the old shape impossible.
        """
        result = start(MISSING_TARGET, state_dir=state_dir)
        assert result.started is False
        assert result.already_running is False
        assert result.code == TARGET_UNAVAILABLE_CODE
        assert MISSING_TARGET.split(":")[0] in result.detail
        assert not (state_dir / PIDFILE_NAME).exists()

    def test_start_reports_a_child_that_dies_at_import(self, state_dir: Path, make_target) -> None:
        target, env = make_target("broken", BROKEN_TARGET)
        result = start(target, state_dir=state_dir, env=env, confirm_timeout=5.0)
        assert result.started is False
        assert result.code == CHILD_EXITED_EARLY_CODE
        assert result.stderr_path is not None
        # The child recorded WHY, and neither the result nor the ledger carries
        # the target's own exception text (lesson 5: no speech in a record).
        assert TARGET_UNAVAILABLE_CODE in _ledger_codes(state_dir)
        assert "Traceback" not in result.detail
        assert "explodes" not in result.detail
        assert "explodes" not in (state_dir / LEDGER_FILENAME).read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "nocolon",
            "a:b:c",
            "../etc/passwd:main",
            "os;rm -rf /:main",
            "mod:main\x00",
            "mod:ma in",
            "a" * 400 + ":main",
            "-mevil:main",
            "mod:主",
        ],
    )
    def test_a_malformed_target_is_refused_before_any_import(self, bad: str) -> None:
        resolved, error = resolve_target(bad)
        assert resolved is None
        assert error

    def test_a_resolvable_target_returns_a_runnable_factory(
        self, make_target, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target, env = make_target("resolvable", IDLE_TARGET)
        monkeypatch.syspath_prepend(env["PYTHONPATH"])
        factory, error = resolve_target(target)
        assert error is None
        assert factory is not None
        assert hasattr(factory(), "run")


class TestRunDaemonInProcess:
    def test_a_clean_run_exits_with_the_targets_code(self, state_dir: Path) -> None:
        state = DaemonState(state_dir)
        exiter = _Recorder()

        class App:
            def run(self, stop_event: threading.Event) -> int:
                stop_event.set()
                return 0

        app = App()
        with pytest.raises(SystemExit):
            run_daemon(app, state=state, exit_process=exiter, install_signal_handlers=False)
        assert exiter.code == 0

    def test_the_watchdog_hard_exits_and_records_first(self, state_dir: Path) -> None:
        """Criterion 1's bound, proved without a subprocess: the ledger is written FIRST."""
        state = DaemonState(state_dir)
        exiter = _Recorder(raises=False)
        parked = threading.Event()

        class App:
            def run(self, stop_event: threading.Event) -> int:
                threading.Thread(target=parked.wait, daemon=False, name="parked").start()
                parked.wait()  # never woken: only the watchdog can end this
                return 0

        runner = DaemonRunner(App(), state=state, exit_process=exiter, shutdown_deadline=0.3)
        worker = threading.Thread(
            target=lambda: runner.run(install_signal_handlers=False), daemon=True
        )
        worker.start()
        time.sleep(0.05)
        runner.request_stop("test")
        deadline = time.monotonic() + 5.0
        while exiter.code is None and time.monotonic() < deadline:
            time.sleep(0.01)
        parked.set()
        assert exiter.code is not None, "the watchdog never fired"
        assert HARD_EXIT_CODE in _ledger_codes(state_dir)

    def test_lingering_non_daemon_threads_are_recorded_on_a_clean_exit(
        self, state_dir: Path
    ) -> None:
        state = DaemonState(state_dir)
        exiter = _Recorder()
        release = threading.Event()

        class App:
            def run(self, stop_event: threading.Event) -> int:
                threading.Thread(target=release.wait, daemon=False, name="lingerer").start()
                return 0

        try:
            app = App()
            with pytest.raises(SystemExit):
                run_daemon(app, state=state, exit_process=exiter, install_signal_handlers=False)
        finally:
            release.set()
        assert THREADS_LINGERING_CODE in _ledger_codes(state_dir)

    def test_a_target_that_raises_is_recorded_not_propagated(self, state_dir: Path) -> None:
        state = DaemonState(state_dir)
        exiter = _Recorder()

        class App:
            def run(self, stop_event: threading.Event) -> int:
                raise RuntimeError("target blew up")

        app = App()
        with pytest.raises(SystemExit):
            run_daemon(app, state=state, exit_process=exiter, install_signal_handlers=False)
        assert exiter.code != 0
        codes = _ledger_codes(state_dir)
        assert any(code.startswith("lifecycle-") for code in codes)

    def test_a_targets_shutdown_is_called_and_its_failure_recorded(self, state_dir: Path) -> None:
        state = DaemonState(state_dir)
        exiter = _Recorder()
        called: list[float] = []

        class App:
            def run(self, stop_event: threading.Event) -> int:
                return 0

            def shutdown(self, deadline: float) -> None:
                called.append(deadline)
                raise RuntimeError("shutdown blew up")

        app = App()
        with pytest.raises(SystemExit):
            run_daemon(app, state=state, exit_process=exiter, install_signal_handlers=False)
        assert called
        assert called[0] > 0
        assert any(c.startswith("lifecycle-") for c in _ledger_codes(state_dir))
