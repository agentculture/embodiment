"""Shared helpers for the ``test_daemon_lifecycle`` parts."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import pytest

import embodiment.daemon.lifecycle as lifecycle_mod
from embodiment.daemon.state import LEDGER_FILENAME, STATE_DIR_ENV_VAR

# ── fake targets, as real modules a real child interpreter imports ───────────

#: Waits for the stop event and returns cleanly — the happy path.
IDLE_TARGET = """
class App:
    def run(self, stop_event):
        stop_event.wait()
        return 0


def main():
    return App()
"""

#: A NON-daemon thread parked forever on a blocking read, and a main thread
#: parked the same way. PEP 475 restarts an interrupted ``os.read``, so the
#: signal handler alone can never unpark either one: only the watchdog's hard
#: exit ends this process. This is criterion 1's "reader thread parked in a
#: blocking call", reproduced rather than simulated.
PARKED_TARGET = """
import os
import threading


def _park(read_fd):
    os.read(read_fd, 1)  # nothing is ever written to the other end


class App:
    def run(self, stop_event):
        r1, _w1 = os.pipe()
        threading.Thread(target=_park, args=(r1,), daemon=False, name="parked-reader").start()
        r2, _w2 = os.pipe()
        os.read(r2, 1)
        return 0


def main():
    return App()
"""

#: Ignores SIGTERM outright, so the graceful path never runs and ``stop`` must
#: escalate to SIGKILL to keep its bound.
DEAF_TARGET = """
import signal
import time


class App:
    def run(self, stop_event):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while True:
            time.sleep(0.05)


def main():
    return App()
"""

#: Raises at import, so the child dies before it can take the pidfile record to
#: ``running``.
BROKEN_TARGET = """
raise RuntimeError("this target explodes at import")
"""

#: A target module that genuinely does not exist, for the tests that need
#: ``start`` to refuse. Under ``embodiment.daemon`` so the refusal is about the
#: *module* being absent rather than about an unimportable parent package.
MISSING_TARGET = "embodiment.daemon.nope:main"

#: The REAL machine-wide fallback directory, captured at import time — before
#: any fixture repoints ``tempfile`` — so a test can prove it was never touched.
#: It is machine-global (``<tempdir>/embodiment-state-<uid>``, t4) and is where
#: a real daemon would live, so a test that writes into it is writing into the
#: operator's running system. Never delete it from a test either: a stale one is
#: evidence of which suite is still misbehaving.
REAL_FALLBACK_DIR = Path(tempfile.gettempdir()) / f"embodiment-state-{os.getuid()}"


def _snapshot(path: Path) -> object:
    """Everything about *path* that a write would change. Never raises."""
    try:
        entries = sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in path.iterdir())
        return (True, path.stat().st_mtime_ns, entries)
    except OSError:
        return (False, None, [])


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A per-test state dir, and a per-test tempdir for t4's fallback path.

    ``tempfile`` is repointed three ways on purpose. ``gettempdir`` covers this
    process; ``tempfile.tempdir`` covers anything that reads the module
    attribute directly; and ``TMPDIR`` covers **spawned children**, which
    compute their own fallback in their own interpreter and would otherwise
    land in the machine-wide :data:`REAL_FALLBACK_DIR`.
    """
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    fake_tmp = tmp_path / "tmp"
    fake_tmp.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(fake_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(fake_tmp), raising=False)
    monkeypatch.setenv("TMPDIR", str(fake_tmp))
    state = tmp_path / "state"
    monkeypatch.setenv(STATE_DIR_ENV_VAR, str(state))
    return state


@pytest.fixture(autouse=True)
def _never_spawn_the_real_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test in this file may start the REAL daemon application.

    Three tests here and in ``test_cli_lifecycle.py`` used ``start()`` with no
    target as a convenient way to exercise "the target module does not exist",
    because ``embodiment.daemon.app`` did not exist yet. When t15 built it,
    those tests quietly turned into tests that **launch a real detached daemon
    on every suite run and never stop it** — three had to be killed by hand.

    No assertion could have caught that, because nothing about the tests
    changed. So the guard is structural and lives at the choke point: any call
    to :func:`~embodiment.daemon.lifecycle.start` that would use
    :data:`DEFAULT_TARGET` fails the test instead of spawning. Both bindings
    are patched — the module attribute the CLI reaches through
    ``lifecycle.start(...)``, and this module's own imported ``start`` name,
    which a plain ``monkeypatch.setattr`` on the module would not touch.
    Patching ``DEFAULT_TARGET`` alone would not do it either: ``start``'s own
    default argument was bound at definition time.
    """
    real_start = lifecycle_mod.start

    def guarded(target: str = lifecycle_mod.DEFAULT_TARGET, **kwargs: object):
        if target == lifecycle_mod.DEFAULT_TARGET:
            pytest.fail(
                "this test would start the REAL daemon application "
                f"({lifecycle_mod.DEFAULT_TARGET}) as a detached process that nothing "
                f"stops. Pass an explicit target — {MISSING_TARGET} to exercise a "
                "missing one, or a fake module via the make_target fixture."
            )
        return real_start(target, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(lifecycle_mod, "start", guarded)
    monkeypatch.setitem(globals(), "start", guarded)


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def make_target(tmp_path: Path) -> Callable[[str, str], tuple[str, dict[str, str]]]:
    """Write a fake target module and return ``(dotted, env)`` for ``start``."""
    fakes = tmp_path / "fakes"
    fakes.mkdir(exist_ok=True)

    def make(name: str, source: str) -> tuple[str, dict[str, str]]:
        (fakes / f"{name}.py").write_text(source, encoding="utf-8")
        return f"{name}:main", {"PYTHONPATH": str(fakes)}

    return make


@pytest.fixture
def reaper():
    """Kill every pid a test started, however the test ended."""
    pids: list[int] = []
    yield pids
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            continue


def _is_gone(pid: int) -> bool:
    """Has *pid* really stopped running?

    ``os.kill(pid, 0)`` is not enough here and the reason is worth stating: a
    daemon started from *this* process is this process's child, so between its
    exit and pytest reaping it, it is a **zombie** — dead, but still signalable.
    The production callers never see that (``embodiment stop`` is not the
    daemon's parent, and the CLI process that started it has exited, so init
    reaps it), but a test that asserted on ``os.kill`` alone would be asserting
    on the harness rather than on the daemon.
    """
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    return stat_line.rpartition(")")[2].split()[0] == "Z"


def _wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_gone(pid):
            return True
        time.sleep(0.02)
    return _is_gone(pid)


def _ledger_codes(state_dir: Path) -> list[str]:
    path = state_dir / LEDGER_FILENAME
    if not path.exists():
        return []
    codes = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            codes.append(json.loads(line)["code"])
    return codes


def _stat_line(comm: str, starttime: int) -> str:
    """A synthetic ``/proc/<pid>/stat`` line whose field 22 is *starttime*.

    Built rather than hand-written because the index is easy to get wrong:
    after the last ``)`` the remaining fields start at field 3 (``state``), so
    field 22 sits at index 19.
    """
    after = ["S"] + [str(value) for value in range(1, 19)] + [str(starttime), "999", "888"]
    return f"7 ({comm}) " + " ".join(after) + "\n"


def _dead_pid() -> int:
    """A pid that is definitely not running: a real child, waited for and reaped."""
    proc = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
        [sys.executable, "-c", "pass"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    proc.wait(timeout=30)
    return proc.pid


# ── the daemon-side stop path, in process ────────────────────────────────────


class _Recorder:
    """Captures the exit code instead of ending the interpreter.

    ``raises=True`` stands in for ``os._exit``'s "control never comes back"
    on the main path. The watchdog path passes ``raises=False``: raising out
    of a daemon thread is not a better simulation, only a noisier one.
    """

    def __init__(self, *, raises: bool = True) -> None:
        self.code: int | None = None
        self._raises = raises

    def __call__(self, code: int) -> None:
        self.code = code
        if self._raises:
            raise SystemExit(code)


class _NullRunnable:
    """A target that returns immediately; the runner's own state is the subject."""

    def run(self, stop_event: threading.Event) -> int:
        return 0
