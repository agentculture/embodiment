"""embodiment.daemon.lifecycle.spawn — spawning the child and confirming it is up.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from embodiment.daemon.lifecycle.constants import (
    _POLL_INTERVAL,
    _PRIVATE_FILE_MODE,
    CHILD_EXITED_EARLY_CODE,
    DAEMON_STDERR_NAME,
    DEFAULT_STDERR_LOG_MAX_BYTES,
    NO_STATE_DIR_CODE,
    PIDFILE_SCHEMA,
    STALE_PIDFILE_RECLAIMED_CODE,
    START_UNCONFIRMED_CODE,
    STATE_RUNNING,
    STDERR_LOG_TRUNCATED_CODE,
)
from embodiment.daemon.lifecycle.pidfile import PidFile, _process_start_time, _record_pid
from embodiment.daemon.lifecycle.status_cmd import StartResult
from embodiment.daemon.state import DaemonState, DegradationLedger
from embodiment.safe_reason import describe_exception


def _open_stderr_log(directory: Path, ledger: DegradationLedger) -> tuple[Optional[int], Path]:
    """Open ``daemon.err`` append-only at 0600, bounding it across runs.

    Opened ``O_NOFOLLOW`` and then measured and truncated **through the
    descriptor**, never through the path: a symlink planted at ``daemon.err``
    would otherwise make ``start`` truncate whatever it points at.
    """
    path = directory / DAEMON_STDERR_NAME
    try:
        fd = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, _PRIVATE_FILE_MODE
        )
    except OSError:
        return None, path
    try:
        os.fchmod(fd, _PRIVATE_FILE_MODE)
        size = os.fstat(fd).st_size
    except OSError:
        size = 0
    if size > DEFAULT_STDERR_LOG_MAX_BYTES:
        try:
            os.ftruncate(fd, 0)
        except OSError as exc:
            ledger.append(
                STDERR_LOG_TRUNCATED_CODE, f"could not truncate: {describe_exception(exc)}"
            )
        else:
            ledger.append(
                STDERR_LOG_TRUNCATED_CODE,
                f"discarded {size} bytes of the previous run's stderr before starting",
            )
    return fd, path


def _child_argv(
    python: Optional[str], target: str, directory: Path, fd: int, shutdown_deadline: float
) -> list[str]:
    """The exact argv of the daemon child. Fixed shape, no shell, no user text."""
    return [
        python or sys.executable,
        "-m",
        "embodiment.daemon.lifecycle",
        "--target",
        target,
        "--state-dir",
        str(directory),
        "--pidfile-fd",
        str(fd),
        "--shutdown-deadline",
        repr(float(shutdown_deadline)),
    ]


def _spawn(
    *,
    pidfile: PidFile,
    state: DaemonState,
    target: str,
    env: Optional[dict[str, str]],
    python: Optional[str],
    shutdown_deadline: float,
    confirm_timeout: float,
    reclaimed_elsewhere: tuple[str, ...] = (),
) -> StartResult:
    """The spawn half of :func:`start`, with the lock already held."""
    directory = state.dir
    assert directory is not None  # nosec B101 - the caller checked it
    ledger = state.ledger

    previous, _ = pidfile.read()
    reclaimed = None
    if previous is not None and previous.get("state") != "exited":
        reclaimed = _record_pid(previous)
        ledger.append(
            STALE_PIDFILE_RECLAIMED_CODE,
            f"reclaimed a pidfile left by pid {reclaimed} that no longer holds its lock",
        )

    log_fd, log_path = _open_stderr_log(directory, ledger)
    if log_fd is None:
        pidfile.unlink()
        detail = f"could not open {log_path} for the daemon's stderr"
        ledger.append(NO_STATE_DIR_CODE, detail)
        return StartResult(
            False,
            False,
            state_dir=str(directory),
            target=target,
            reclaimed_elsewhere=reclaimed_elsewhere,
            code=NO_STATE_DIR_CODE,
            detail=detail,
        )

    child_env = os.environ.copy()
    child_env.update(env or {})
    child_env["EMBODIMENT_STATE_DIR"] = str(directory)
    token = os.urandom(8).hex()

    try:
        proc = subprocess.Popen(  # nosec B603 - fixed argv, shell=False, no user text
            _child_argv(python, target, directory, pidfile.fd or -1, shutdown_deadline),
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            start_new_session=True,
            pass_fds=(pidfile.fd,) if pidfile.fd is not None else (),
            cwd=str(directory),
            env=child_env,
            close_fds=True,
        )
    except OSError as exc:
        pidfile.unlink()
        detail = f"could not spawn the daemon: {describe_exception(exc)}"
        ledger.append(CHILD_EXITED_EARLY_CODE, detail)
        return StartResult(
            False,
            False,
            state_dir=str(directory),
            target=target,
            reclaimed_elsewhere=reclaimed_elsewhere,
            code=CHILD_EXITED_EARLY_CODE,
            detail=detail,
        )
    finally:
        try:
            os.close(log_fd)
        except OSError:
            pass  # narrow except; our copy of a descriptor the child now owns

    pidfile.write(
        {
            "schema": PIDFILE_SCHEMA,
            "pid": proc.pid,
            "token": token,
            "target": target,
            "state": "spawned",
            "started_at": time.time(),
            # Half of the daemon's identity, recorded as early as it can be:
            # a later ``stop`` compares it against /proc before every  signal, so a
            # recycled pid can never be mistaken for this process.
            "start_time": _process_start_time(proc.pid),
        }
    )
    return _confirm(
        proc=proc,
        pidfile=pidfile,
        ledger=ledger,
        directory=directory,
        target=target,
        log_path=log_path,
        reclaimed=reclaimed,
        reclaimed_elsewhere=reclaimed_elsewhere,
        confirm_timeout=confirm_timeout,
    )


def _confirm(
    *,
    proc: "subprocess.Popen[bytes]",
    pidfile: PidFile,
    ledger: DegradationLedger,
    directory: Path,
    target: str,
    log_path: Path,
    reclaimed: Optional[int],
    reclaimed_elsewhere: tuple[str, ...],
    confirm_timeout: float,
) -> StartResult:
    """Wait for the child to say it is running, or to die trying."""
    deadline = time.monotonic() + confirm_timeout
    while True:
        record, _ = pidfile.read()
        if record is not None and record.get("state") == STATE_RUNNING:
            return StartResult(
                True,
                False,
                pid=proc.pid,
                state_dir=str(directory),
                target=target,
                stderr_path=str(log_path),
                reclaimed_stale_pid=reclaimed,
                reclaimed_elsewhere=reclaimed_elsewhere,
                detail=f"daemon running as pid {proc.pid}",
            )
        rc = proc.poll()
        if rc is not None:
            detail = (
                f"the daemon process exited with code {rc} before it began running; "
                f"its output is in {log_path}"
            )
            ledger.append(CHILD_EXITED_EARLY_CODE, f"child exited with code {rc} during start")
            return StartResult(
                False,
                False,
                state_dir=str(directory),
                target=target,
                stderr_path=str(log_path),
                reclaimed_stale_pid=reclaimed,
                reclaimed_elsewhere=reclaimed_elsewhere,
                code=CHILD_EXITED_EARLY_CODE,
                detail=detail,
            )
        if time.monotonic() >= deadline:
            detail = (
                f"the daemon process (pid {proc.pid}) did not report itself running "
                f"within {confirm_timeout}s; its output is in {log_path}"
            )
            ledger.append(START_UNCONFIRMED_CODE, f"pid {proc.pid} unconfirmed after start")
            return StartResult(
                False,
                False,
                pid=proc.pid,
                state_dir=str(directory),
                target=target,
                stderr_path=str(log_path),
                reclaimed_stale_pid=reclaimed,
                reclaimed_elsewhere=reclaimed_elsewhere,
                code=START_UNCONFIRMED_CODE,
                detail=detail,
            )
        time.sleep(_POLL_INTERVAL)
