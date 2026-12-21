"""embodiment.daemon.lifecycle_stop — the bounded stop.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon.lifecycle_constants import (
    _POLL_INTERVAL,
    DEFAULT_KILL_GRACE,
    DEFAULT_STOP_TIMEOUT,
    IDENTITY_UNVERIFIABLE_CODE,
    NO_STATE_DIR_CODE,
    REFUSED_PID_CODE,
    SIGNAL_FAILED_CODE,
    STOP_ESCALATED_CODE,
    STOP_TARGET_CHANGED_CODE,
    STOP_UNCONFIRMED_CODE,
)
from embodiment.daemon.lifecycle_pidfile import (
    _probe_locked,
    _record_pid,
    _signallable,
    read_pid_record,
)
from embodiment.daemon.lifecycle_status import StopResult
from embodiment.daemon.lifecycle_target import _Candidate, _live, _scan
from embodiment.daemon.state import LEDGER_FILENAME, DaemonState, DegradationLedger
from embodiment.safe_reason import describe_exception


def _facade() -> Any:
    """The ``lifecycle`` module, looked up at call time so a patch of its names lands."""
    from embodiment.daemon import lifecycle

    return lifecycle


@dataclass(frozen=True)
class _TargetCheck:
    """Whether the process about to be signalled is still the daemon."""

    #: Safe to send a signal to this pid right now.
    safe: bool
    #: ``True`` proved, ``False`` disproved, ``None`` unknowable (no ``/proc``).
    verified: Optional[bool]
    #: A fixed vocabulary — never free text, never anything about the stranger.
    reason: str


def _verify_target(pidfile: Path, pid: int, expected_start: Optional[int]) -> _TargetCheck:
    """Re-prove the daemon's identity immediately before signalling it.

    Called once per signal rather than once per :func:`stop`, because the
    whole hazard lives in the gap: the daemon can exit between the scan and
    the ``os.kill``, and the kernel can hand pid *N* to another process of the
    same user, which would then receive our ``SIGTERM`` — and, worse, our
    ``SIGKILL``. ``_signallable`` does not cover it (the stranger is ours to
    signal) and neither does ``EPERM`` (we have permission).

    Three facts are re-read, in the order that makes each cheap:

    1. the lock is still held — if it is free the daemon is already gone and
       there is nothing to signal;
    2. the pidfile still names the same pid;
    3. the live process's start time still equals the one recorded for the
       daemon, which is what a recycled pid cannot fake.

    ``expected_start`` of ``None`` means the pair was never obtainable, so the
    check degrades to today's pid-only behaviour and says so through
    ``verified=None`` rather than refusing to stop the daemon.

    This narrows the window to the microseconds between the ``/proc`` read and
    the ``kill``; it does not close it. ``os.pidfd_open`` would, and is not
    available on this interpreter.
    """
    locked, _ = _probe_locked(pidfile)
    if locked is not True:
        return _TargetCheck(False, None, "lock-released")
    record, _ = read_pid_record(pidfile)
    if _record_pid(record) != pid:
        return _TargetCheck(False, False, "pid-changed")
    if expected_start is None:
        return _TargetCheck(True, None, "start-time-unavailable")
    current = _facade()._process_start_time(pid)
    if current is None:
        return _TargetCheck(True, None, "start-time-unavailable")
    if current != expected_start:
        return _TargetCheck(False, False, "start-time-changed")
    return _TargetCheck(True, True, "verified")


def _wait_for_release(pidfile: Path, seconds: float) -> bool:
    """Wait up to *seconds* for the pidfile's lock to go free."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        locked, _ = _probe_locked(pidfile)
        if locked is not True:
            return True
        time.sleep(_POLL_INTERVAL)
    locked, _ = _probe_locked(pidfile)
    return locked is not True


def stop(
    *,
    state_dir: Optional[str | Path] = None,
    timeout: float = DEFAULT_STOP_TIMEOUT,
    kill_grace: float = DEFAULT_KILL_GRACE,
) -> StopResult:
    """Stop the running daemon within a bounded time. Never raises.

    ``SIGTERM``, then at most *timeout* waiting for the lock to be released,
    then ``SIGKILL`` and at most *kill_grace* more. Escalation is recorded
    (:data:`STOP_ESCALATED_CODE`) because a daemon that had to be killed did
    not shut down, and that is a fact about the run, not an implementation
    detail. Stopping nothing is not an error: the result says ``was_running``
    is ``False`` and carries no code.
    """
    began = time.monotonic()
    candidates, scan_error = _scan(state_dir)
    if scan_error is not None:
        return StopResult(False, False, code=NO_STATE_DIR_CODE, detail=scan_error)
    live = _live(candidates)
    if live is None:
        return _nothing_to_stop(candidates)

    ledger = DegradationLedger(live.dir / LEDGER_FILENAME)
    pid = _record_pid(live.record)
    refusal = _signallable(pid)
    if refusal is not None:
        ledger.append(REFUSED_PID_CODE, refusal)
        return StopResult(
            False,
            True,
            pid=pid,
            state_dir=str(live.dir),
            waited_seconds=time.monotonic() - began,
            code=REFUSED_PID_CODE,
            detail=refusal,
        )
    assert pid is not None  # nosec B101 - _signallable already vouched for it

    target = _StopTarget(
        pidfile=live.pidfile,
        dir=live.dir,
        pid=pid,
        expected_start=_expected_start_time(live.record, pid),
        ledger=ledger,
        began=began,
    )

    failure = _signal_target(target, signal.SIGTERM, False)
    if failure is not None:
        return failure

    if _wait_for_release(live.pidfile, timeout):
        return target.result(True, confirmed=True, detail=f"daemon {pid} stopped")

    ledger.append(
        STOP_ESCALATED_CODE,
        f"pid {pid} did not exit within {timeout}s of SIGTERM; escalating to SIGKILL",
    )
    failure = _signal_target(target, signal.SIGKILL, True)
    if failure is not None:
        return failure

    if _wait_for_release(live.pidfile, kill_grace):
        return target.result(
            True,
            escalated=True,
            confirmed=True,
            detail=f"daemon {pid} did not shut down and was killed",
        )

    detail = f"pid {pid} still holds the daemon lock after SIGKILL"
    ledger.append(STOP_UNCONFIRMED_CODE, detail)
    return target.result(
        False, escalated=True, confirmed=False, code=STOP_UNCONFIRMED_CODE, detail=detail
    )


def _nothing_to_stop(candidates: list[_Candidate]) -> StopResult:
    """The result for a ``stop`` that found no live lock anywhere."""
    # The same precedence rule ``status`` follows: a live lock in ANY
    # candidate is the thing to stop, but with nothing live the answer is
    # reported against the PRIMARY directory. A dead record in the
    # machine-wide fallback is not something to stop, and naming it here
    # would point the operator at the wrong directory.
    primary = candidates[0] if candidates else None
    return StopResult(
        False,
        False,
        state_dir=str(primary.dir) if primary is not None else None,
        detail="no running daemon found in any candidate state directory",
    )


def _expected_start_time(record: Optional[dict[str, Any]], pid: int) -> Optional[int]:
    """The process start time the daemon's identity is checked against."""
    # The daemon's identity: the pid PLUS the moment its process started. The
    # child records the pair at spawn; if it is missing (an older pidfile, or
    # no /proc at spawn time) it is captured here, right after the lock probe
    # — later than ideal, still before any signal.
    recorded_start = record.get("start_time") if record else None
    if isinstance(recorded_start, int) and not isinstance(recorded_start, bool):
        return recorded_start
    return _facade()._process_start_time(pid)


@dataclass
class _StopTarget:
    """The daemon :func:`stop` is signalling, and what each signal learned about it."""

    pidfile: Path
    dir: Path
    pid: int
    expected_start: Optional[int]
    ledger: DegradationLedger
    #: When ``stop`` began, for ``waited_seconds``.
    began: float
    #: The latest :attr:`_TargetCheck.verified`, carried onto every result.
    verified: Optional[bool] = None
    #: The unverifiable degradation is recorded once per stop, not once per signal.
    unverifiable_recorded: bool = False

    def result(
        self,
        stopped: bool,
        *,
        escalated: bool = False,
        confirmed: bool = False,
        code: Optional[str] = None,
        detail: str = "",
    ) -> StopResult:
        """A :class:`StopResult` about this target, stamped with what is known now."""
        return StopResult(
            stopped,
            True,
            pid=self.pid,
            escalated=escalated,
            confirmed=confirmed,
            state_dir=str(self.dir),
            waited_seconds=time.monotonic() - self.began,
            identity_verified=self.verified,
            code=code,
            detail=detail,
        )


def _signal_target(target: _StopTarget, sig: int, escalating: bool) -> Optional[StopResult]:
    """Signal the target only if it is still the daemon. Returns a result to
    return early, or ``None`` to carry on to :func:`_wait_for_release`."""
    check = _facade()._verify_target(target.pidfile, target.pid, target.expected_start)
    target.verified = check.verified
    if check.safe and check.verified is None and not target.unverifiable_recorded:
        # Signalling without having been able to prove identity. That is
        # the old behaviour, which is fine, but it is a degradation of
        # this check and the host is told (C3) — once per stop, not once
        # per signal.
        target.unverifiable_recorded = True
        target.ledger.append(
            IDENTITY_UNVERIFIABLE_CODE,
            f"could not prove pid {target.pid} is the daemon ({check.reason}); "
            "signalling on the pid alone",
        )
    if not check.safe:
        if check.reason != "lock-released":
            # A named code and the reason only. NOT the stranger's pid,
            # its name or anything else about it: this is a record, and
            # the process that inherited the pid is not ours to describe.
            target.ledger.append(
                STOP_TARGET_CHANGED_CODE,
                f"refused to signal pid {target.pid}: {check.reason}",
            )
        return None
    try:
        os.kill(target.pid, sig)
    except OSError as exc:
        target.ledger.append(
            SIGNAL_FAILED_CODE,
            f"signal {int(sig)} to pid {target.pid}: {describe_exception(exc)}",
        )
        return target.result(
            False,
            escalated=escalating,
            code=SIGNAL_FAILED_CODE,
            detail=f"could not signal pid {target.pid}: {describe_exception(exc)}",
        )
    return None


def _reduced_state_snapshot(state: DaemonState) -> dict[str, Any]:
    """``DaemonState.status()`` reduced to what may safely ride in a pidfile.

    Counts and paths only. ``last_write_error`` and ``ledger.last`` are
    deliberately dropped: they are free-form strings, and a reader that wants
    them can read the ledger, which is where they already live.
    """
    snapshot = state.status()
    log = snapshot.get("operational_log", {})
    ledger = snapshot.get("ledger", {})
    return {
        "state_dir": snapshot.get("state_dir"),
        "persistence": snapshot.get("persistence", "ok"),
        "operational_log": {
            "size_bytes": log.get("size_bytes"),
            "max_bytes": log.get("max_bytes"),
            "write_error_count": log.get("write_error_count", 0),
        },
        "ledger": {
            "count": ledger.get("count", 0),
            "write_error_count": ledger.get("write_error_count", 0),
        },
    }
