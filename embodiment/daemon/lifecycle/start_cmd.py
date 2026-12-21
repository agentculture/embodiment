"""embodiment.daemon.lifecycle.start_cmd — starting the detached daemon.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from embodiment.daemon.lifecycle.constants import (
    _MAX_TARGET_LEN,
    DEFAULT_SHUTDOWN_DEADLINE,
    DEFAULT_START_CONFIRM_TIMEOUT,
    DEFAULT_TARGET,
    NO_STATE_DIR_CODE,
    PIDFILE_NAME,
    PIDFILE_SCHEMA,
    STALE_PIDFILE_RECLAIMED_CODE,
    START_BUSY_CODE,
    TARGET_INVALID_CODE,
    TARGET_UNAVAILABLE_CODE,
)
from embodiment.daemon.lifecycle.pidfile import PidFile, _record_pid
from embodiment.daemon.lifecycle.spawn import _spawn
from embodiment.daemon.lifecycle.status_cmd import StartResult
from embodiment.daemon.lifecycle.target import (
    _Candidate,
    _live,
    _scan,
    _target_is_findable,
    _validate_target,
)
from embodiment.daemon.state import LEDGER_FILENAME, DaemonState, DegradationLedger


def start(
    target: str = DEFAULT_TARGET,
    *,
    state_dir: Optional[str | Path] = None,
    env: Optional[dict[str, str]] = None,
    python: Optional[str] = None,
    shutdown_deadline: float = DEFAULT_SHUTDOWN_DEADLINE,
    confirm_timeout: float = DEFAULT_START_CONFIRM_TIMEOUT,
) -> StartResult:
    """Start the daemon in a detached background process. Idempotent; never raises.

    Returns ``already_running=True`` without spawning anything when a daemon
    already holds the lock in *any* candidate state directory. Returns
    ``started=True`` only once the child has taken its own pidfile record to
    ``running`` — the plan's "a counter that increments, not ``armed ==
    True``". Every other outcome carries a ``code`` and a ``detail``, and is
    also appended to the ledger.
    """
    invalid = _validate_target(target)
    if invalid is not None:
        return StartResult(
            False,
            False,
            target=str(target)[:_MAX_TARGET_LEN],
            code=TARGET_INVALID_CODE,
            detail=invalid,
        )

    candidates, scan_error = _scan(state_dir)
    if scan_error is not None:
        return StartResult(False, False, target=target, code=NO_STATE_DIR_CODE, detail=scan_error)
    existing = _live(candidates)
    if existing is not None:
        return StartResult(
            False,
            True,
            pid=_record_pid(existing.record),
            state_dir=str(existing.dir),
            target=target,
            detail="a daemon is already running",
        )

    state = DaemonState(state_dir)
    if state.dir is None:
        return StartResult(
            False,
            False,
            target=target,
            code=NO_STATE_DIR_CODE,
            detail="no state directory could be created, so no daemon could be claimed",
        )
    directory = state.dir
    ledger = state.ledger

    missing = _target_is_findable(
        target, (env or {}).get("PYTHONPATH", os.environ.get("PYTHONPATH"))
    )
    if missing is not None:
        ledger.append(TARGET_UNAVAILABLE_CODE, missing)
        return StartResult(
            False,
            False,
            state_dir=str(directory),
            target=target,
            code=TARGET_UNAVAILABLE_CODE,
            detail=missing,
        )

    pidfile = PidFile(directory / PIDFILE_NAME)
    if not pidfile.acquire():
        racer = _live(_scan(state_dir)[0])
        if racer is not None:
            return StartResult(
                False,
                True,
                pid=_record_pid(racer.record),
                state_dir=str(racer.dir),
                target=target,
                detail="a daemon is already running",
            )
        detail = (
            f"could not take the exclusive lock on {directory / PIDFILE_NAME}: "
            f"{pidfile.last_error or 'unknown reason'}"
        )
        ledger.append(START_BUSY_CODE, detail)
        return StartResult(
            False,
            False,
            state_dir=str(directory),
            target=target,
            code=START_BUSY_CODE,
            detail=detail,
        )

    elsewhere = _reclaim_other_candidates(candidates, directory, ledger)

    try:
        return _spawn(
            pidfile=pidfile,
            state=state,
            target=target,
            env=env,
            python=python,
            shutdown_deadline=shutdown_deadline,
            confirm_timeout=confirm_timeout,
            reclaimed_elsewhere=elsewhere,
        )
    finally:
        # The child inherited the same open file description, so closing our
        # copy leaves the lock held by the daemon and only by the daemon.
        pidfile.close()


def _reclaim_other_candidates(
    candidates: list[_Candidate], primary: Path, ledger: DegradationLedger
) -> tuple[str, ...]:
    """Mark stale pidfiles in the OTHER candidate directories as exited.

    Without this, a daemon that died uncleanly in the machine-wide fallback
    directory leaves a record nothing ever clears: a later ``start`` succeeds in
    the primary directory and the corpse stays for good. Reclaiming it is the
    same act ``start`` already performs on the primary directory's own stale
    pidfile, and it is recorded the same way — in *that* directory's ledger, so
    the evidence of the unclean death survives the record being overwritten.

    Only a pidfile whose lock is **free** is touched; a live one was already
    handled (``start`` returns ``already_running`` before reaching here). Never
    raises: a directory that cannot be written to is simply left alone.
    """
    reclaimed: list[str] = []
    for candidate in candidates:
        if candidate.dir == primary or not candidate.pidfile_exists:
            continue
        if candidate.locked is not False or candidate.record is None:
            continue
        if candidate.record.get("state") == "exited":
            continue
        dead = _record_pid(candidate.record)
        foreign = PidFile(candidate.pidfile)
        if not foreign.acquire():
            continue
        try:
            record = dict(candidate.record)
            record.update(
                {
                    "schema": PIDFILE_SCHEMA,
                    "state": "exited",
                    "reclaimed": True,
                    "hard_exit": True,
                    "stopped_at": time.time(),
                }
            )
            if foreign.write(record) is not None:
                continue
            detail = (
                f"reclaimed a pidfile left by pid {dead} in a non-primary state "
                f"directory that no longer holds its lock"
            )
            DegradationLedger(candidate.dir / LEDGER_FILENAME).append(
                STALE_PIDFILE_RECLAIMED_CODE, detail
            )
            ledger.append(STALE_PIDFILE_RECLAIMED_CODE, f"{detail} ({candidate.dir})")
            reclaimed.append(str(candidate.dir))
        finally:
            foreign.close()
    return tuple(reclaimed)
