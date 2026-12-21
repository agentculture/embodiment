"""embodiment.daemon.state_jsonl — the bounded, locked JSONL log both logs are built on.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.

Append below the bound, rewrite only when crossing it
------------------------------------------------------
Every write used to pay for a full read-rewrite-``fsync``-rename of the whole
file, even when the file was nowhere near its bound — measured at 3.38 ms and
3.43 ms per write for a 62 kB file against a 1 MB bound and a 20 kB file at
its 20 kB bound respectively: identical, because the cost scaled with file
size and disk latency, not with how close the file was to its limit. Below
the bound, :func:`_append_line` now does a true ``O_APPEND`` write of exactly
one line — no read, no rewrite, cost independent of file size. A write is
routed to the expensive rewrite path (:func:`_bounded_rewrite_append`) ONLY
when appending the new line would push the file over *max_bytes*; when that
happens, the file is trimmed not to *max_bytes* itself but down to
:data:`_LOW_WATER_RATIO` of it (75%), so the freed 25% of headroom buys
roughly that many bytes' worth of subsequent writes — hundreds of small
records, for the sizes this module deals in — as plain appends again before
another rewrite is needed. Trimming to exactly *max_bytes* would instead
rewrite on almost every single write once a log is full, which is the same
defect restated at the boundary rather than fixed. The size-never-exceeds-
the-bound invariant holds after EVERY write either way: an append is only
taken when it is already known to stay at or under the bound, and a rewrite
always trims to *low_water_bytes* ≤ *max_bytes*, so the boundary case (a
write landing exactly on a full log) still keeps the guarantee.

Concurrency: append atomicity is a stated assumption, not just relied on
-----------------------------------------------------------------------------
Two threads appending to the same log must never interleave bytes within a
line. A single ``os.write()`` to a local, regular file opened with
``O_APPEND`` is atomic on Linux — the kernel serializes the seek-to-end and
the write under the inode lock for the duration of one ``write()`` syscall,
for any size that one syscall actually transfers (unlike ``PIPE_BUF``, which
bounds atomicity for pipes/FIFOs specifically, not regular files) — but this
module does not rely on that alone: every :meth:`_BoundedJsonlLog._write` and
:meth:`DegradationLedger.append` is additionally serialized behind a lock, so
correctness holds even on a filesystem where single-``write()`` atomicity
does not (network filesystems such as NFS are the known exception; this
module has not been measured against one). The lock also closes a race the
kernel's write atomicity alone would not: two threads independently deciding
"we're under the bound, append" from a stale size read could together push
the file over it; holding the lock across the whole decide-then-write makes
that decision atomic too.

One lock per PATH, process-wide — not one per instance
-------------------------------------------------------------
That lock used to be per-INSTANCE, which is only as strong as "every writer
on a file is the same object." It is not: two calls to
:meth:`DaemonState.open_transcript` for the same session id used to each
mint an independent :class:`TranscriptLog` on the same file, and two
:class:`DaemonState` objects pointed at the same directory each mint their
own :class:`OperationalLog`/:class:`DegradationLedger`. Measured with two
independently-locked instances on one 3 kB-bounded file, two threads writing
400 records each: 25 records survived, but the two instances' own
``evicted_records`` summed to 807 against 800 written — a rewrite ran over a
stale read from the OTHER instance's writes and silently dropped MORE than
it should have, while both instances' counters kept counting as if nothing
had been lost. No write error, nothing in ``status()`` — a second silent
loss on top of the first (see "a bounded buffer counts what it drops" above)
that counting alone cannot catch when the thing racing is the lock itself.

:func:`_lock_for_path` fixes this at the root: a module-level registry,
keyed by the RESOLVED path and guarded by its own lock (a handful of paths
for a process's lifetime — no weak-reference cleanup is worth the
complexity here), hands out the SAME ``threading.Lock`` to every
:class:`_BoundedJsonlLog`/:class:`DegradationLedger` instance ever
constructed on that path in this process. :meth:`DaemonState.open_transcript`
also now caches its return per ``session_id`` (a second call for the same id
returns the identical object — pinned by a test), which removes the most
common way two instances on one path would arise in practice; the registry
lock is the fix for the general case, including the one caching cannot
reach (two separate :class:`DaemonState` objects on the same directory).

Explicitly out of scope: a SECOND PROCESS writing the same path. This
registry is in-process memory only and coordinates nothing across processes
— the daemon design keeps exactly one process per state directory (a
pidfile-guarded single-instance lock, plan task t5, not this one), which is
the actual control against a cross-process collision.

on_degrade never runs while a write lock is held
------------------------------------------------------
A hook passed as ``on_degrade`` might itself write to the SAME log instance
(a host logging "I got told about a degradation" back into its own
operational log, say) — if the hook fired while :func:`_lock_for_path`'s
lock were still held, that write would try to re-acquire a lock this
thread already holds and deadlock forever (``threading.Lock`` is not
re-entrant; measured: a 2 s wait that never returns). Every write path
collects what it needs to tell ``on_degrade`` — a ``(code, detail)`` pair —
while the lock is held, but only CALLS the hook after the ``with`` block
that holds the lock has exited, whether the write succeeded, failed, or hit
an oversize record. One rule, one code path, for every reason a write can
degrade.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.daemon.state_constants import _LOW_WATER_RATIO, OVERSIZE_RECORD_CODE
from embodiment.daemon.state_files import _append_line, _probe_tail
from embodiment.daemon.state_paths import _lock_for_path


def _state() -> Any:
    """The ``state`` module, looked up at call time so a patch of its names lands."""
    from embodiment.daemon import state

    return state


class _BoundedJsonlLog:
    """Shared implementation behind :class:`OperationalLog` and :class:`TranscriptLog`.

    Not part of the public surface — both public classes exist as distinct
    types on purpose (see the module docstring's "different file" discipline)
    even though their mechanics are identical.

    Every write goes through :meth:`_append_or_rewrite`, which appends
    (:func:`_append_line`, cheap, no file read) when that stays under
    *max_bytes*, and only reaches the expensive rewrite
    (:func:`_bounded_rewrite_append`) when appending would cross it — see the
    module docstring's "append below the bound, rewrite only when crossing
    it" section. *fsync* is a required, explicit, per-subclass choice (see
    the module docstring's fsync policy section) — there is deliberately no
    default, so a new subclass cannot inherit a policy by accident. Every
    write is serialized behind the PROCESS-WIDE lock every instance on this
    same path shares (:func:`_lock_for_path`, module docstring's "one lock
    per PATH, process-wide" section), and ``on_degrade`` is always called
    AFTER that lock is released (module docstring's "on_degrade never runs
    while a write lock is held" section) — never from inside
    :meth:`_append_or_rewrite` itself.

    *path* may be ``None`` — the no-persistence floor (module docstring):
    every :meth:`_write` is dropped and counted on :attr:`write_errors`
    rather than the object being unusable.

    Counters — all in memory only, never persisted:

    * :attr:`evicted_records` / :attr:`rewrites` / :attr:`oversize_records` —
      see the module docstring's "a bounded buffer counts what it drops"
      section.
    * :attr:`fragments_dropped` — a torn fragment a trim popped, counted
      separately from a real evicted record (module docstring's "a trimmed
      torn fragment is not an evicted record" section).
    * :attr:`probe_errors` — the tail-newline probe itself failed and a
      prefix was written defensively (module docstring's "an unreadable
      tail is treated as dirty" section).

    All mutated only from :meth:`_append_or_rewrite` while the process-wide
    path lock is held, so they are exact under concurrent writers, same as
    everything else that lock protects.
    """

    def __init__(
        self,
        path: Optional[str | Path],
        *,
        max_bytes: int,
        fsync: bool,
        on_degrade: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._path = Path(path) if path is not None else None
        self._max_bytes = max_bytes
        self._fsync = fsync
        self._on_degrade = on_degrade
        self._lock = _lock_for_path(self._path) if self._path is not None else threading.Lock()
        self._oversize_degraded = False
        #: Failures to persist a record. Best-effort visibility of last
        #: resort; surfaced by :meth:`DaemonState.status`.
        self.write_errors: list[str] = []
        #: Total prior records dropped by every rewrite this instance has
        #: ever done. In-memory only; never persisted.
        self.evicted_records: int = 0
        #: How many times the expensive rewrite path has run.
        self.rewrites: int = 0
        #: Records whose own encoded size alone exceeds *max_bytes* — never
        #: written, always counted, see :data:`OVERSIZE_RECORD_CODE`.
        self.oversize_records: int = 0
        #: Torn fragments a trim popped, counted separately from real
        #: evicted records — see the class docstring.
        self.fragments_dropped: int = 0
        #: Times the tail-newline probe itself failed (an unreadable file) —
        #: a prefix was written defensively regardless; see the class
        #: docstring.
        self.probe_errors: int = 0

    @property
    def path(self) -> Optional[Path]:
        return self._path

    @property
    def persistent(self) -> bool:
        """``False`` in no-persistence mode — see the class docstring."""
        return self._path is not None

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def fsync(self) -> bool:
        """This instance's fsync-per-write policy — see the module docstring."""
        return self._fsync

    def _write(self, record: dict[str, Any]) -> None:
        if self._path is None:
            self.write_errors.append("no persistence available: dropped one record")
            return
        try:
            line = json.dumps(record, sort_keys=True)
        except (TypeError, ValueError) as exc:
            self._record_serialization_failure(record, exc)
            return
        pending_degrade: Optional[tuple[str, str]] = None
        try:
            with self._lock:
                pending_degrade = self._append_or_rewrite(line)
        except OSError as exc:
            reason = f"{type(exc).__name__}: {exc}"
            self.write_errors.append(reason)
            pending_degrade = ("log-write-failed", reason)
        # ONE call site for the hook, always after the lock is released — a
        # hook that writes back to this same log would otherwise deadlock on
        # a lock this thread still held. See the module docstring's
        # "on_degrade never runs while a write lock is held" section.
        if pending_degrade is not None and self._on_degrade is not None:
            code, detail = pending_degrade
            try:
                self._on_degrade(code, detail)
            except OSError:
                pass  # narrow except; the degrade hook must never itself raise

    def _record_serialization_failure(self, record: dict[str, Any], exc: Exception) -> None:
        """A record with a field ``json.dumps`` cannot encode never raises out
        of :meth:`_write`. Names each offending field and its TYPE — never
        ``repr()`` of the value, which could carry exactly the kind of
        arbitrary or sensitive payload this module never logs elsewhere.
        """
        bad_fields = []
        for key, value in record.items():
            try:
                json.dumps(value)
            except (TypeError, ValueError):
                bad_fields.append(f"{key}:{type(value).__name__}")
        if not bad_fields:
            bad_fields = [f"<unknown field>:{type(exc).__name__}"]
        self.write_errors.append(f"record dropped, not JSON-serializable: {', '.join(bad_fields)}")

    def _append_or_rewrite(self, line: str) -> Optional[tuple[str, str]]:
        """Called with the process-wide path lock held. Picks the cheap or
        expensive path.

        An oversize record (encoded size alone over *max_bytes*) is never
        written; a plain append is taken when it stays under the bound
        (O(1): one tail probe, one ``stat()``, no file read); only a genuine
        crossing reaches the rewrite path, which is where the eviction count
        comes from. Returns a pending ``(code, detail)`` for
        :meth:`_write` to hand ``on_degrade`` AFTER releasing the lock, or
        ``None`` when nothing needs to degrade — this method itself never
        calls the hook.
        """
        assert self._path is not None  # guarded by the caller
        encoded_body_len = len(line.encode("utf-8")) + 1  # + the line's own trailing newline
        if encoded_body_len > self._max_bytes:
            return self._record_oversize(encoded_body_len)
        try:
            current_size = self._path.stat().st_size
        except OSError:
            current_size = 0
        needs_prefix, probe_error = _probe_tail(self._path)
        if probe_error:
            self.probe_errors += 1
        prefix_len = 1 if needs_prefix else 0
        if current_size + prefix_len + encoded_body_len <= self._max_bytes:
            _append_line(self._path, line, fsync=self._fsync, prefix_needed=needs_prefix)
            return None
        low_water_bytes = int(self._max_bytes * _LOW_WATER_RATIO)
        dropped_records, dropped_fragments = _state()._bounded_rewrite_append(
            self._path, line, self._max_bytes, low_water_bytes
        )
        self.rewrites += 1
        self.evicted_records += dropped_records
        self.fragments_dropped += dropped_fragments
        return None

    def _record_oversize(self, encoded_len: int) -> Optional[tuple[str, str]]:
        """Count an oversize record; return a pending degrade for the FIRST
        occurrence only (deduped) — the caller invokes it after releasing
        the lock (never from here — see :meth:`_append_or_rewrite`).
        """
        self.oversize_records += 1
        if self._oversize_degraded:
            return None
        self._oversize_degraded = True
        detail = f"record of {encoded_len} bytes exceeds the {self._max_bytes}-byte bound"
        return OVERSIZE_RECORD_CODE, detail

    def status(self) -> dict[str, Any]:
        """This instance's own counters plus its write-error status — what
        :meth:`DaemonState.status` surfaces for the operational log, and what
        a caller holding a :class:`TranscriptLog` directly can read the same
        way.
        """
        return {
            "evicted_records": self.evicted_records,
            "rewrites": self.rewrites,
            "oversize_records": self.oversize_records,
            "fragments_dropped": self.fragments_dropped,
            "probe_errors": self.probe_errors,
            **_write_error_status(self.write_errors),
        }

    def read_all(self) -> list[dict[str, Any]]:
        """Every readable record, oldest first. Skips a torn last line, if any."""
        if self._path is None or not self._path.exists():
            return []
        try:
            raw = self._path.read_text(encoding="utf-8")
        except OSError:
            return []
        records: list[dict[str, Any]] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records


def _write_error_status(errors: list[str]) -> dict[str, Any]:
    """The piece of ``status()`` shared by every log/ledger surface."""
    return {
        "write_error_count": len(errors),
        "last_write_error": errors[-1] if errors else None,
    }
