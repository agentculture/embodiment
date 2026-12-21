"""embodiment.daemon.lifecycle.status_cmd — the result records and the truthful status report.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon.lifecycle.constants import (
    _LEDGER_TAIL,
    DEFAULT_TARGET,
    STATE_RUNNING,
    STATE_UNAVAILABLE,
)
from embodiment.daemon.lifecycle.pidfile import _record_pid
from embodiment.daemon.lifecycle.target import (
    _Candidate,
    _candidate_note,
    _classify,
    _identity_of,
    _live,
    _scan,
    _validate_target,
)
from embodiment.daemon.state import LEDGER_FILENAME, DegradationLedger


@dataclass(frozen=True)
class StartResult:
    """What :func:`start` did. Never an exception; the CLI turns it into one."""

    started: bool
    already_running: bool
    pid: Optional[int] = None
    state_dir: Optional[str] = None
    target: str = DEFAULT_TARGET
    stderr_path: Optional[str] = None
    reclaimed_stale_pid: Optional[int] = None
    #: Other candidate state directories whose stale pidfile this start
    #: reclaimed, so a corpse in the machine-wide fallback cannot outlive
    #: every future start.
    reclaimed_elsewhere: tuple[str, ...] = ()
    code: Optional[str] = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "started": self.started,
            "already_running": self.already_running,
            "pid": self.pid,
            "state_dir": self.state_dir,
            "target": self.target,
            "stderr_path": self.stderr_path,
            "reclaimed_stale_pid": self.reclaimed_stale_pid,
            "reclaimed_elsewhere": list(self.reclaimed_elsewhere),
            "code": self.code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class StopResult:
    """What :func:`stop` did, including whether it had to escalate."""

    stopped: bool
    was_running: bool
    pid: Optional[int] = None
    escalated: bool = False
    confirmed: bool = False
    waited_seconds: float = 0.0
    state_dir: Optional[str] = None
    #: Whether the process signalled was proved to be the daemon — ``True``
    #: (pid AND start time matched immediately before each signal), ``False``
    #: (they did not, so nothing was signalled) or ``None`` (no ``/proc``, so
    #: the pair could not be checked; today's pid-only behaviour, reported
    #: rather than hidden).
    identity_verified: Optional[bool] = None
    code: Optional[str] = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "stopped": self.stopped,
            "was_running": self.was_running,
            "pid": self.pid,
            "escalated": self.escalated,
            "confirmed": self.confirmed,
            "waited_seconds": round(self.waited_seconds, 3),
            "state_dir": self.state_dir,
            "identity_verified": self.identity_verified,
            "code": self.code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class StatusReport:
    """The truthful answer to "is Gwen running?".

    ``state`` is one of :data:`STATE_RUNNING`, :data:`STATE_STOPPED`,
    :data:`STATE_DEAD_UNCLEAN` or :data:`STATE_UNAVAILABLE`. ``running`` means
    a process holds the pidfile's lock — it is **not** evidence that the daemon
    heard anything (the plan's third lesson); what it heard is a counter, and
    counters live in the operational log and the ledger, both reported here.
    """

    state: str
    pid: Optional[int] = None
    state_dir: Optional[str] = None
    pidfile: Optional[str] = None
    target: Optional[str] = None
    since: Optional[float] = None
    exit_code: Optional[int] = None
    hard_exit: Optional[bool] = None
    unfinished_threads: Optional[int] = None
    #: Why the last stop was requested — ``signal-15``, ``run-returned``, or
    #: whatever the control API passed — sanitised to the token charset.
    #: ``None`` for a daemon that is running, or one that died without
    #: recording a stop at all, which is itself the interesting case.
    stop_reason: Optional[str] = None
    #: For a ``running`` daemon: whether the recorded ``(pid, start time)``
    #: still matches the live process. ``None`` when it is not running or
    #: ``/proc`` cannot answer.
    identity_verified: Optional[bool] = None
    ledger: dict[str, Any] = field(default_factory=dict)
    daemon_state: Optional[dict[str, Any]] = None
    candidates: list[str] = field(default_factory=list)
    #: What the OTHER candidate state directories hold, as
    #: ``{state_dir, state, pid, since}`` notes. Never the headline: a dead
    #: record in the machine-wide fallback directory is a note about another
    #: directory, not this machine's state.
    other_candidates: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "pid": self.pid,
            "state_dir": self.state_dir,
            "pidfile": self.pidfile,
            "target": self.target,
            "since": self.since,
            "exit_code": self.exit_code,
            "hard_exit": self.hard_exit,
            "unfinished_threads": self.unfinished_threads,
            "stop_reason": self.stop_reason,
            "identity_verified": self.identity_verified,
            "ledger": self.ledger,
            "daemon_state": self.daemon_state,
            "candidates": list(self.candidates),
            "other_candidates": list(self.other_candidates),
            "detail": self.detail,
        }


def _ledger_view(directory: Optional[Path]) -> dict[str, Any]:
    """A read-only view of a state dir's ledger. Never writes, never raises."""
    if directory is None:
        return {"path": None, "count": 0, "last": None, "recent": []}
    ledger = DegradationLedger(directory / LEDGER_FILENAME)
    summary = ledger.status()
    summary["recent"] = [record.to_dict() for record in ledger.read_all()[-_LEDGER_TAIL:]]
    return summary


def status(*, state_dir: Optional[str | Path] = None) -> StatusReport:
    """Report the daemon's state truthfully. Reads only; starts nothing.

    Deliberately does **not** construct a :class:`DaemonState`: that creates
    directories, sweeps temp files and appends degradation records, and a
    status call that changes what it reports is not a status call. The
    ``DaemonState.status()`` counters a reader wants are carried across the
    process boundary instead — the daemon writes a reduced snapshot of them
    into its own pidfile record, so ``daemon_state`` is *the daemon's* view,
    taken when it started, while ``ledger`` is read fresh on every call.

    Which candidate directory speaks
    ---------------------------------
    Searching every candidate exists to **find a live daemon** that fell back
    during bootstrap — not to let a *dead* one in another directory answer for
    the one the operator named. So:

    1. a **live lock in any candidate** is the headline, and the report names
       the directory it was found in;
    2. otherwise the **primary** (named, or resolved) directory's own state is
       the headline — stopped, dead, or never started;
    3. any other candidate holding a pidfile is a secondary note in
       :attr:`StatusReport.other_candidates`, never the headline.

    Rule 2 is not cosmetic. The machine-wide fallback directory
    (``<tempdir>/embodiment-state-<uid>``) is shared by every invocation on the
    box, nothing but a later ``start`` ever clears it, and letting a corpse
    there win made ``embodiment status`` report ``dead (unclean)`` on a
    perfectly healthy machine until someone deleted a file in ``/tmp`` by hand.
    """
    candidates, scan_error = _scan(state_dir)
    names = [str(c.dir) for c in candidates]
    if not candidates:
        return StatusReport(
            state=STATE_UNAVAILABLE,
            candidates=names,
            ledger=_ledger_view(None),
            detail=scan_error or "no candidate state directory could be resolved",
        )

    headline = _live(candidates) or candidates[0]
    state, detail = _classify(headline)
    identity = _identity_of(headline) if state == STATE_RUNNING else None
    notes = [
        note
        for candidate in candidates
        if candidate is not headline and (note := _candidate_note(candidate)) is not None
    ]
    return _report(state, headline, names, scan_error or detail, notes, identity)


def _report(
    state: str,
    candidate: _Candidate,
    names: list[str],
    detail: str,
    other_candidates: Optional[list[dict[str, Any]]] = None,
    identity_verified: Optional[bool] = None,
) -> StatusReport:
    """Build one :class:`StatusReport` from a scanned candidate. One code path."""
    record = candidate.record or {}
    target = record.get("target")
    return StatusReport(
        state=state,
        pid=_record_pid(record),
        state_dir=str(candidate.dir),
        pidfile=str(candidate.pidfile) if candidate.pidfile_exists else None,
        target=target if isinstance(target, str) and _validate_target(target) is None else None,
        since=record.get("started_at") if isinstance(record.get("started_at"), float) else None,
        exit_code=record.get("exit_code") if isinstance(record.get("exit_code"), int) else None,
        hard_exit=record.get("hard_exit") if isinstance(record.get("hard_exit"), bool) else None,
        unfinished_threads=(
            record.get("unfinished_threads")
            if isinstance(record.get("unfinished_threads"), int)
            else None
        ),
        stop_reason=(
            record.get("stop_reason") if isinstance(record.get("stop_reason"), str) else None
        ),
        ledger=_ledger_view(candidate.dir if candidate.readable else None),
        daemon_state=(
            record.get("daemon_state") if isinstance(record.get("daemon_state"), dict) else None
        ),
        candidates=names,
        identity_verified=identity_verified,
        other_candidates=list(other_candidates or []),
        detail=detail or (candidate.detail or ""),
    )
