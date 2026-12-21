"""embodiment.daemon.lifecycle_target — resolving the target and scanning for daemon processes.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.daemon.lifecycle_constants import (
    _MAX_TARGET_LEN,
    _TARGET_RE,
    _UNUSABLE_PREFIX,
    PIDFILE_NAME,
    STATE_DEAD_UNCLEAN,
    STATE_RUNNING,
    STATE_STOPPED,
    STATE_UNAVAILABLE,
)
from embodiment.daemon.lifecycle_pidfile import (
    _probe_locked,
    _process_start_time,
    _record_pid,
    read_pid_record,
)
from embodiment.daemon.state import candidate_state_dirs
from embodiment.safe_reason import describe_exception


def _validate_target(dotted: str) -> Optional[str]:
    """Format check only — no import, no filesystem. Returns a detail or ``None``."""
    if not isinstance(dotted, str) or not dotted:
        return "target must be a non-empty 'package.module:attribute' string"
    if len(dotted) > _MAX_TARGET_LEN:
        return f"target is too long ({len(dotted)} chars; the limit is {_MAX_TARGET_LEN})"
    if not _TARGET_RE.match(dotted):
        return (
            "target must look like 'package.module:attribute' using only "
            "letters, digits and underscores"
        )
    return None


def resolve_target(dotted: str) -> tuple[Optional[Callable[[], Any]], Optional[str]]:
    """Import *dotted* and return its zero-argument factory. Never raises.

    Returns ``(factory, None)`` or ``(None, why not)``. The format is checked
    *before* anything is imported, so a hostile string never reaches the import
    machinery. Importing a module runs its code, which is why this happens in
    the daemon child and never in the CLI process (:func:`start` checks only
    that the module is *findable*).
    """
    invalid = _validate_target(dotted)
    if invalid is not None:
        return None, invalid
    module_name, _, attribute = dotted.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        return None, f"cannot import {module_name}: {describe_exception(exc)}"
    except Exception as exc:  # noqa: BLE001  # a target's own import-time failure
        return None, f"{module_name} failed at import: {describe_exception(exc)}"
    factory = getattr(module, attribute, None)
    if factory is None:
        return None, f"{module_name} has no attribute {attribute!r}"
    if not callable(factory):
        return None, f"{module_name}:{attribute} is not callable"
    return factory, None


def _target_is_findable(dotted: str, child_path: Optional[str] = None) -> Optional[str]:
    """Is the target's module importable *without* importing it? Never raises.

    The pre-flight :func:`start` runs so a missing daemon application is a
    clean error rather than a child that dies at import. It searches the path
    the **child** will use, not this process's: *child_path* is the
    ``PYTHONPATH`` the child inherits, prepended to ``sys.path`` for the
    duration of the lookup and removed again, so the check answers the
    question actually being asked.
    """
    module_name = dotted.partition(":")[0]
    extra = [entry for entry in (child_path or "").split(os.pathsep) if entry]
    original = list(sys.path)
    if extra:
        sys.path[:0] = extra
        importlib.invalidate_caches()
    try:
        spec = importlib.util.find_spec(module_name)
    except (ImportError, AttributeError, ValueError) as exc:
        return f"cannot locate {module_name}: {describe_exception(exc)}"
    finally:
        if extra:
            sys.path[:] = original
            importlib.invalidate_caches()
    if spec is None:
        return f"no module named {module_name}"
    return None


@dataclass(frozen=True)
class _Candidate:
    """One state directory a daemon could be living in, as found on disk."""

    dir: Path
    exists: bool
    readable: bool
    pidfile: Path
    pidfile_exists: bool
    locked: Optional[bool]
    record: Optional[dict[str, Any]]
    detail: Optional[str]


def _scan(override: Optional[str | Path] = None) -> tuple[list[_Candidate], Optional[str]]:
    """Every candidate state dir, in the order a writer would have used them.

    ``status`` and ``stop`` must find a daemon that fell back to t4's
    deterministic temp directory during bootstrap, so neither may look only at
    the preferred path.

    Returns ``(candidates, why there are none)``. Two "never raise" cases were
    found by attacking this function and are handled rather than propagated:

    * an override that cannot be *resolved* — an embedded NUL, or a path the
      OS rejects outright;
    * an override that is **blank**. ``Path("")`` resolves to the *current
      working directory*, so ``--state-dir ''`` would silently make the daemon
      claim a pidfile in whatever directory the operator happened to be in,
      including a git checkout. That is exactly the cwd-dependence t4 exists to
      prevent, so it is refused instead of resolved.

    Per-candidate probing is guarded too: a single unusable path (too long,
    a vanished mount) marks that candidate and lets the scan continue to the
    next one, because the *other* candidate may well hold a live daemon.
    """
    if isinstance(override, str) and not override.strip():
        return [], "state directory override is blank; pass a path or omit the flag"
    try:
        directories = candidate_state_dirs(override)
    except (ValueError, OSError, RuntimeError) as exc:
        return [], f"{_UNUSABLE_PREFIX}: {describe_exception(exc)}"
    found: list[_Candidate] = []
    seen: set[Path] = set()
    for directory in directories:
        if directory in seen:
            continue
        seen.add(directory)
        found.append(_probe_candidate(directory))
    if found and (found[0].detail or "").startswith(_UNUSABLE_PREFIX):
        return found, found[0].detail
    return found, None


def _probe_candidate(directory: Path) -> _Candidate:
    """Look at one candidate state directory. Never raises."""
    pidfile = directory / PIDFILE_NAME
    detail: Optional[str] = None
    try:
        exists = directory.is_dir()
        readable = exists and os.access(directory, os.R_OK | os.X_OK)
        pidfile_exists = readable and pidfile.is_file()
    except (OSError, ValueError) as exc:
        return _Candidate(
            dir=directory,
            exists=False,
            readable=False,
            pidfile=pidfile,
            pidfile_exists=False,
            locked=None,
            record=None,
            detail=f"{_UNUSABLE_PREFIX}: {describe_exception(exc)}",
        )
    if exists and not readable:
        detail = f"{directory} exists but is not readable"
    locked: Optional[bool] = None
    record: Optional[dict[str, Any]] = None
    if pidfile_exists:
        locked, lock_detail = _probe_locked(pidfile)
        record, record_detail = read_pid_record(pidfile)
        detail = lock_detail or record_detail or detail
    return _Candidate(
        dir=directory,
        exists=exists,
        readable=readable,
        pidfile=pidfile,
        pidfile_exists=pidfile_exists,
        locked=locked,
        record=record,
        detail=detail,
    )


def _classify(candidate: _Candidate) -> tuple[str, str]:
    """``(state, detail)`` for ONE candidate, judged on its own.

    Judging each candidate separately is what keeps a dead record in the
    machine-wide fallback directory from speaking for the directory the
    operator actually named — see :func:`status`.
    """
    if (candidate.detail or "").startswith(_UNUSABLE_PREFIX):
        return STATE_UNAVAILABLE, candidate.detail or ""
    if not candidate.exists:
        return STATE_UNAVAILABLE, (
            "no state directory exists yet, so a daemon running without "
            "persistence could not be seen from here"
        )
    if not candidate.readable:
        return STATE_UNAVAILABLE, candidate.detail or f"{candidate.dir} is not readable"
    if not candidate.pidfile_exists:
        return STATE_STOPPED, "no daemon has left a pidfile in this state directory"
    if candidate.locked is True:
        return STATE_RUNNING, ""
    if candidate.record is None:
        return STATE_DEAD_UNCLEAN, candidate.detail or "a pidfile is present but unreadable"
    if candidate.record.get("state") == "exited":
        return STATE_STOPPED, "the daemon exited and said so"
    return STATE_DEAD_UNCLEAN, "a pidfile says 'running' but nothing holds its lock"


def _identity_of(candidate: _Candidate) -> Optional[bool]:
    """Does the live process still match the ``(pid, start time)`` recorded?

    ``True`` proved, ``False`` disproved — a pidfile naming a process that is
    not the one that wrote it, which is worth seeing in ``status`` rather than
    only at ``stop`` time — and ``None`` when ``/proc`` cannot answer.
    """
    record = candidate.record or {}
    pid = _record_pid(record)
    recorded = record.get("start_time")
    if pid is None or not isinstance(recorded, int) or isinstance(recorded, bool):
        return None
    current = _process_start_time(pid)
    return None if current is None else current == recorded


def _candidate_note(candidate: _Candidate) -> Optional[dict[str, Any]]:
    """A secondary-note entry for *candidate*, or ``None`` if it has nothing to say."""
    if not candidate.pidfile_exists:
        return None
    state, _ = _classify(candidate)
    record = candidate.record or {}
    since = record.get("started_at")
    return {
        "state_dir": str(candidate.dir),
        "state": state,
        "pid": _record_pid(record),
        "since": since if isinstance(since, float) else None,
    }


def _live(candidates: list[_Candidate]) -> Optional[_Candidate]:
    return next((c for c in candidates if c.pidfile_exists and c.locked is True), None)
