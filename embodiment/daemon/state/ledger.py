"""embodiment.daemon.state.ledger — the degradation record and its ledger.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.

Crash durability, stated precisely
------------------------------------
The ledger is deliberately NOT size-bounded — a background daemon's few
recorded degradations are the one thing this module must never lose to a
rotation, and their record shape is small enough that unbounded growth is not
the risk bounded logs exist to prevent. :class:`OperationalLog` and
:class:`TranscriptLog` ARE bounded, exactly as their acceptance criterion
requires ("the log never exceeds its configured size") — see the next two
sections for how that bound is now kept cheap.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon.state.constants import LEDGER_FSYNC_PER_APPEND
from embodiment.daemon.state.files import _append_line
from embodiment.daemon.state.paths import _lock_for_path


@dataclass(frozen=True)
class DegradationRecord:
    """One host-visible transition (C3), as it lands on disk."""

    ts: float
    code: str
    detail: str
    id: str

    def to_dict(self) -> dict[str, Any]:
        return {"ts": self.ts, "code": self.code, "detail": self.detail, "id": self.id}

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "DegradationRecord":
        return DegradationRecord(
            ts=float(data.get("ts", 0.0)),
            code=str(data.get("code", "")),
            detail=str(data.get("detail", "")),
            id=str(data.get("id", "")),
        )


class DegradationLedger:
    """An append-only, crash-durable JSONL ledger of degradation records.

    Every :meth:`append` is a true ``O_APPEND`` write (:func:`_append_line`),
    ``fsync``\\ ed before returning (:data:`LEDGER_FSYNC_PER_APPEND`) — there
    is no in-memory buffer that a crash could lose, and no read of the
    existing file (the ledger is never rewritten; it only ever grows).
    :meth:`status` (and :meth:`read_all`, which it is built on) tolerates a
    torn final line, which is what an interrupted append looks like on disk:
    everything before it stays readable, and :func:`_append_line`'s own
    torn-line guard means the NEXT append after one starts on a fresh line
    rather than gluing onto the fragment. Every append is serialized behind
    the PROCESS-WIDE lock every instance on this same path shares — see
    :func:`_lock_for_path` and the module docstring's "one lock per PATH,
    process-wide" section.

    *path* may be ``None`` — the no-persistence floor described in the module
    docstring, used when :class:`DaemonState` could not create a state
    directory anywhere. A ``None``-path ledger is still a working object:
    every :meth:`append` is simply dropped and counted on
    :attr:`write_errors`, and reads report an always-empty ledger, rather than
    a caller needing a special case for "there is no ledger".
    """

    def __init__(self, path: Optional[str | Path]) -> None:
        self._path = Path(path) if path is not None else None
        self._lock = _lock_for_path(self._path) if self._path is not None else threading.Lock()
        #: Records this instance could not persist at all (the ledger file's
        #: own directory is unwritable, or there is no directory at all).
        #: Best-effort visibility of last resort; normally empty. Surfaced by
        #: :meth:`DaemonState.status`.
        self.write_errors: list[str] = []

    @property
    def path(self) -> Optional[Path]:
        return self._path

    @property
    def persistent(self) -> bool:
        """``False`` in no-persistence mode — see the class docstring."""
        return self._path is not None

    def append(self, code: str, detail: str = "") -> Optional[DegradationRecord]:
        """Append one record. Returns it on success, ``None`` on failure.

        Never raises: a failure to persist is itself recorded, in memory, on
        :attr:`write_errors` — the last-resort degradation of a subsystem
        whose whole job is recording degradations.
        """
        record = DegradationRecord(ts=time.time(), code=code, detail=detail, id=uuid.uuid4().hex)
        if self._path is None:
            self.write_errors.append(f"no persistence available: {code}: {detail}")
            return None
        line = json.dumps(record.to_dict(), sort_keys=True)
        try:
            with self._lock:
                _append_line(self._path, line, fsync=LEDGER_FSYNC_PER_APPEND)
        except OSError as exc:
            self.write_errors.append(f"{type(exc).__name__}: {exc}")
            return None
        return record

    def read_all(self) -> list[DegradationRecord]:
        """Every readable record, oldest first. A torn last line is skipped."""
        if self._path is None or not self._path.exists():
            return []
        try:
            raw = self._path.read_text(encoding="utf-8")
        except OSError:
            return []
        records: list[DegradationRecord] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                # A crash mid-write tears exactly the LAST line; earlier
                # entries are already fsync'd whole. Skip it rather than fail
                # the whole read.
                continue
            records.append(DegradationRecord.from_dict(data))
        return records

    def status(self) -> dict[str, Any]:
        """A summary ``status`` can read after a crash: count and the last entry."""
        records = self.read_all()
        return {
            "path": str(self._path) if self._path is not None else None,
            "count": len(records),
            "last": records[-1].to_dict() if records else None,
        }
