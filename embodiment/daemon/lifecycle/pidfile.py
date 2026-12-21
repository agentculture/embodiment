"""embodiment.daemon.lifecycle.pidfile — the pidfile claim and the process identity reads.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

from embodiment.daemon.lifecycle.constants import (
    _ACQUIRE_ATTEMPTS,
    _ACQUIRE_RETRY_INTERVAL,
    _MAX_PIDFILE_BYTES,
    _MAX_TOKEN_LEN,
    _PRIVATE_FILE_MODE,
    _SAFE_TOKEN_RE,
    _STARTTIME_INDEX_AFTER_COMM,
    PIDFILE_SCHEMA,
)
from embodiment.safe_reason import describe_exception


@runtime_checkable
class Runnable(Protocol):
    """What a daemon application is: one bounded, stoppable ``run``.

    ``run`` is handed a :class:`threading.Event` that is set when a stop has
    been requested, and is expected to return once it notices. Returning an
    ``int`` sets the process exit code; ``None`` means ``0``. A target may also
    expose ``shutdown(deadline: float) -> None``, called after ``run`` returns;
    neither call is trusted to respect its deadline, which is why
    :class:`DaemonRunner`'s watchdog exists.
    """

    def run(self, stop_event: threading.Event) -> Optional[int]:  # pragma: no cover - protocol
        ...


def _safe_token(value: object, *, limit: int = _MAX_TOKEN_LEN) -> str:
    """The ONE sanitiser: ``[A-Za-z0-9._-]``, length-capped, never empty.

    Every free-form fragment this module records — a thread name, a stop
    reason — passes through here, so no record can carry a path, a NUL, a
    newline, a bidi control or an unbounded string.
    """
    text = _SAFE_TOKEN_RE.sub("-", str(value))[:limit]
    return text or "unnamed"


class PidFile:
    """The daemon's exclusive claim: a locked file carrying a small JSON record.

    :meth:`acquire` returns ``True`` only if this process took the lock. It is
    never a blocking wait — a brief bounded retry absorbs the microsecond-wide
    window in which a concurrent :func:`status` holds the lock for its probe,
    and anything longer than that means a real daemon owns it.

    :meth:`close` is idempotent and never raises (lesson: shutdown is a
    feature). Closing the last descriptor for the open file description is what
    releases the lock, which is exactly why :func:`start` may close its own
    copy while the child keeps the claim.
    """

    def __init__(self, path: str | Path, *, fd: Optional[int] = None) -> None:
        self._path = Path(path)
        self._fd = fd
        #: Why the last :meth:`acquire` failed, if it did. Never raises out.
        self.last_error: Optional[str] = None

    @classmethod
    def from_fd(cls, path: str | Path, fd: int) -> "PidFile":
        """Wrap a descriptor inherited from a parent process (see ``pass_fds``)."""
        return cls(path, fd=fd)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def fd(self) -> Optional[int]:
        return self._fd

    def acquire(self) -> bool:
        """Take the exclusive lock, creating the file 0600. Never raises.

        ``O_NOFOLLOW`` is load-bearing, not decoration: this call *truncates*
        and rewrites whatever it opens, so a symlink planted at ``daemon.pid``
        would otherwise turn ``embodiment start`` into a write primitive
        pointed at any file the user can write. The state directory is 0700
        and ours, which makes that a same-user attack rather than an open one
        — a reason to refuse it cheaply, not a reason to allow it.
        :attr:`last_error` carries why an acquisition failed.
        """
        if self._fd is not None:
            return True
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, _PRIVATE_FILE_MODE)
        except OSError as exc:
            self.last_error = f"could not open {self._path}: {describe_exception(exc)}"
            return False
        try:
            os.fchmod(fd, _PRIVATE_FILE_MODE)
        except OSError:
            pass  # narrow except; the mode is re-asserted, not depended on
        for attempt in range(_ACQUIRE_ATTEMPTS):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.last_error = "another process holds the daemon lock"
                if attempt + 1 < _ACQUIRE_ATTEMPTS:
                    time.sleep(_ACQUIRE_RETRY_INTERVAL)
                    continue
            except OSError as exc:
                self.last_error = f"could not lock {self._path}: {describe_exception(exc)}"
                break
            else:
                self._fd = fd
                return True
        try:
            os.close(fd)
        except OSError:
            pass  # narrow except; closing a descriptor we never locked
        return False

    def read(self) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        """The current record, or ``(None, why not)``. Never raises."""
        if self._fd is not None:
            try:
                raw = os.pread(self._fd, _MAX_PIDFILE_BYTES + 1, 0)
            except OSError as exc:
                return None, describe_exception(exc)
            return _decode_record(raw)
        return read_pid_record(self._path)

    def write(self, record: dict[str, Any]) -> Optional[str]:
        """Replace the record in place. Returns a detail on failure, else ``None``."""
        if self._fd is None:
            return "pidfile is not held by this process"
        try:
            data = json.dumps(record, sort_keys=True).encode("utf-8")
        except (TypeError, ValueError) as exc:
            return f"unserialisable pidfile record: {describe_exception(exc)}"
        try:
            os.ftruncate(self._fd, 0)
            os.pwrite(self._fd, data, 0)
            os.fsync(self._fd)
        except OSError as exc:
            return describe_exception(exc)
        return None

    def unlink(self) -> None:
        """Remove the file. Never raises. Used only before a spawn that failed."""
        try:
            self._path.unlink()
        except OSError:
            pass  # narrow except; already gone is the outcome asked for

    def close(self) -> None:
        """Release the lock and the descriptor. Idempotent; never raises."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            os.close(fd)
        except OSError:
            pass  # narrow except; an already-closed descriptor is the state we want


def _decode_record(raw: bytes) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Parse a pidfile's bytes defensively. Never raises."""
    if not raw:
        return None, "pidfile is empty"
    if len(raw) > _MAX_PIDFILE_BYTES:
        return None, f"pidfile is implausibly large ({len(raw)} bytes); refusing to parse it"
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"unreadable pidfile: {describe_exception(exc)}"
    if not isinstance(data, dict):
        return None, "pidfile does not hold a JSON object"
    schema = data.get("schema")
    if schema != PIDFILE_SCHEMA:
        return None, f"pidfile schema {schema!r} is not {PIDFILE_SCHEMA}"
    return data, None


def read_pid_record(path: str | Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Read a pidfile without touching its lock. Never raises, never writes."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, describe_exception(exc)
    return _decode_record(raw)


def _probe_locked(path: Path) -> tuple[Optional[bool], Optional[str]]:
    """Is anyone holding *path*'s lock? ``(None, detail)`` when unknowable.

    Opened read-only, so this can never create the file — :func:`status` must
    not write. The lock is taken and released immediately when it is free; the
    window is microseconds, and :meth:`PidFile.acquire`'s bounded retry exists
    to absorb exactly it.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, describe_exception(exc)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, None
        except OSError as exc:
            return None, describe_exception(exc)
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as exc:
            return False, describe_exception(exc)
        return False, None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass  # narrow except; the probe's descriptor, nothing depends on it


def _parse_start_time(stat_line: str) -> Optional[int]:
    """Field 22 (``starttime``) of a ``/proc/<pid>/stat`` line. Never raises.

    Parsed **after the last ``)``**, never by splitting the whole line on
    whitespace: field 2 is ``comm``, a process can set it to almost anything,
    and ``prctl(PR_SET_NAME)`` happily accepts spaces and parentheses. A naive
    split reads a field of the process's own choosing as the start time, which
    is the one number this check must not let a process control. After the
    last ``)`` the remaining fields start at field 3, so field 22 is at index
    :data:`_STARTTIME_INDEX_AFTER_COMM`.

    Returns ``None`` — absent, never a guess — for anything that does not parse.
    """
    head, separator, after = stat_line.rpartition(")")
    if not separator or not head:
        return None
    fields = after.split()
    if len(fields) <= _STARTTIME_INDEX_AFTER_COMM:
        return None
    try:
        return int(fields[_STARTTIME_INDEX_AFTER_COMM])
    except ValueError:
        return None


def _process_start_time(pid: int) -> Optional[int]:
    """When *pid*'s process started, in clock ticks since boot. Never raises.

    The second half of a process identity. A pid alone is a slot the kernel
    reuses; a pid **and** the moment that process started is unique for as long
    as the process lives, so a recycled pid can never match the pair recorded
    for the daemon.

    ``None`` means *unknowable here* — no ``/proc`` (not Linux), a hardened
    ``/proc``, or the process is already gone — and callers degrade rather
    than refuse. It is never confused with "does not match".
    """
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    return _parse_start_time(raw)


def _record_pid(record: Optional[dict[str, Any]]) -> Optional[int]:
    """The pid in a record, if it is plausibly one. Never raises."""
    if not record:
        return None
    pid = record.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return None
    if pid <= 0 or pid > 2**31:
        return None
    return pid


def _signallable(pid: Optional[int]) -> Optional[str]:
    """``None`` if *pid* may be signalled, else why it must never be."""
    if pid is None:
        return "the pidfile names no usable pid"
    if pid <= 1:
        return f"refusing to signal pid {pid}"
    if pid == os.getpid():
        return "refusing to signal this process"
    if pid == os.getppid():
        return "refusing to signal this process's parent"
    return None
