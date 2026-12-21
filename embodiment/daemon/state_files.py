"""embodiment.daemon.state_files — the atomic write, the bounded rewrite and the append.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.

A crash mid-append cannot glue the next write to its fragment
-------------------------------------------------------------------
``O_APPEND`` appends raw bytes at the file's current end-of-file, with no
concept of "lines" — so if a previous write was interrupted after writing
some but not all of its bytes, the file ends mid-line with no trailing
newline, and a naive next append would land immediately after that fragment,
merging two records into one line that can never parse (this is a defect,
not merely the well-known "torn last line": the READER already tolerated a
torn last line before this fix, but the record written right after it would
be silently lost forever, not just delayed by one skip). :func:`_append_line`
and :func:`_bounded_rewrite_append` both check whether the file's current
content already ends with a newline and prepend one when it does not, so a
torn fragment always stays on its own (permanently unparseable, correctly
skipped) line and every write after it starts clean. Every reader
(:meth:`DegradationLedger.read_all`, :meth:`_BoundedJsonlLog.read_all` — the
one implementation behind both :class:`OperationalLog` and
:class:`TranscriptLog`) already skips a line that fails to parse rather than
failing the whole read, so this is the write-side half of a guarantee the
read side already held.

fsync policy, stated per log type rather than left to accident
---------------------------------------------------------------------
:data:`LEDGER_FSYNC_PER_APPEND` is ``True``: the ledger IS the crash record,
so every append is flushed and ``fsync``\\ ed before returning — a process
killed at any point leaves every prior append durably on disk. The cost is
one ``fsync`` syscall per degradation, which is rare (a background daemon
that is behaving records at most a handful over its whole run), so paying a
few milliseconds per occurrence is immaterial in aggregate.
:data:`OPERATIONAL_LOG_FSYNC_PER_APPEND` and
:data:`TRANSCRIPT_LOG_FSYNC_PER_APPEND` are both ``False``: an ``fsync``-free
append still reaches the kernel's page cache before ``write()`` returns, so
it survives this PROCESS crashing (the exact scenario the orphaned-temp-file
sweep and the torn-line tolerance above both already assume can happen) —
the only loss window is the kernel or the machine itself going down before
the page cache is flushed, i.e. an OS crash or power loss, which loses at
most the unwritten tail of operational history or conversation transcript.
That is an acceptable trade for logs that are operational record-keeping, not
the crash ledger itself, and it is what removes the per-write ``fsync`` from
the hot spoken-turn path.

An unreadable tail is treated as dirty, never as clean
-------------------------------------------------------------
Deciding whether the next append needs a leading newline (see "a crash
mid-append cannot glue" above) means reading the file's last byte. That
read can itself fail — a file made writable-but-unreadable (mode ``0200``)
by something else touching it, for instance — and treating a failed probe
as "confirmed clean, no prefix needed" glues the new record onto whatever
the file's actual (unread, possibly torn) tail was, with no error anywhere:
the write still reports success. :func:`_probe_tail` treats any probe
failure other than the file simply not existing as UNKNOWN, and unknown is
treated as dirty: a newline prefix is written regardless. A spurious blank
line ahead of a good record is harmless (the reader already skips blank
lines); a record silently glued onto an unread fragment and then dropped by
the reader is a lost record. The probe failure itself is also counted, on
:attr:`~_BoundedJsonlLog.probe_errors`, so this defensive choice is visible
rather than another silent correction.

A trimmed torn fragment is not an evicted record
--------------------------------------------------
A rewrite's trim can pop a line that was never a real record to begin with
— the torn fragment an interrupted earlier write left behind, still sitting
unparsed at the front of the file when a later crossing trims it away.
Counting that as one more "evicted record" overstates how much real history
a log has lost. :func:`_trim_to_low_water` checks whether each popped line
parses as JSON: a real record bumps :attr:`~_BoundedJsonlLog.evicted_records`
as before; an unparsed fragment bumps the separate
:attr:`~_BoundedJsonlLog.fragments_dropped` instead.

Orphaned temp files from an unclean death
---------------------------------------------
A process killed between :func:`_atomic_write_bytes` writing its temp file
and the ``os.replace`` that lands it leaves that temp file behind forever —
nothing else ever removes it. :class:`DaemonState` sweeps for exactly this
module's own temp-file naming pattern (see :func:`_sweep_stale_temp_files`)
in the state directory and ``sessions/`` on every construction and records
ONE degradation naming the count when it finds any, because a nonzero count
is itself evidence of the previous process's unclean death — information
``status()`` should carry forward, not silently clean away.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Optional

from embodiment.daemon.state_constants import _PRIVATE_FILE_MODE, _TMP_FILE_RE


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write *data* to *path* via a same-directory temp file + ``os.replace``.

    The temp file (and, once renamed, *path* itself) is forced to mode 0600
    regardless of umask. Raises ``OSError`` on failure — callers decide how
    to degrade, per this module's "never raise, record instead" discipline;
    this helper stays a plain, honest primitive.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, _PRIVATE_FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        try:
            os.remove(tmp_name)
        except OSError:
            pass  # narrow except; best-effort cleanup of our own temp file
        raise


# Public alias: the ingest spool reuses this writer instead of copying it.
atomic_write_bytes = _atomic_write_bytes


def _trim_to_low_water(combined: bytes, low_water_bytes: int) -> tuple[bytes, int, int]:
    """Drop whole lines from the OLDEST end of *combined* until it fits at or
    under *low_water_bytes*. Only called when *combined* already exceeds
    the caller's ``max_bytes``; a single line larger than that on its own is kept
    alone regardless — nothing smaller is available and the file must stay
    valid JSONL. See :data:`_LOW_WATER_RATIO` for why the target is the low
    water mark and not *max_bytes* itself.

    Returns ``(trimmed, dropped_records, dropped_fragments)``. Each popped
    line is classified by whether it parses as JSON: a real record bumps
    *dropped_records* (what the caller adds to :attr:`_BoundedJsonlLog.
    evicted_records`); a torn fragment an earlier interrupted write left
    behind — never a real record to begin with — bumps *dropped_fragments*
    instead, so eviction counts never overstate how much real history a log
    has lost (see the module docstring's "a trimmed torn fragment is not an
    evicted record" section). Only ever pops from index 0, which is always a
    real prior line — the sentinel empty element ``combined.split(b"\\n")``
    leaves at the end (from the trailing newline) is never popped.
    """
    lines = combined.split(b"\n")
    dropped_records = 0
    dropped_fragments = 0
    # One pass, not lines × dropped: the old loop re-summed every remaining
    # line for each line it popped, and ``pop(0)`` shifted the rest each
    # time — 1.15 s for a 1 MB log, under the path lock (finding 11). A
    # running total decremented per dropped line and a start index make
    # the cost linear in the log; the slice at the end is one copy.
    remaining = sum(len(item) + 1 for item in lines)
    start = 0
    while len(lines) - start > 2 and remaining > low_water_bytes:
        popped = lines[start]
        start += 1
        remaining -= len(popped) + 1
        try:
            json.loads(popped)
        except json.JSONDecodeError:
            dropped_fragments += 1
        else:
            dropped_records += 1
    return b"\n".join(lines[start:]), dropped_records, dropped_fragments


def _bounded_rewrite_append(
    path: Path, line: str, max_bytes: int, low_water_bytes: int
) -> tuple[int, int]:
    """Append *line* to *path* by rewriting it, trimming to *low_water_bytes*
    if the combined size would exceed *max_bytes*.

    The EXPENSIVE path: reads the whole file, so callers route a write here
    only when a plain append (:func:`_append_line`) would cross *max_bytes* —
    see the module docstring's "append below the bound, rewrite only when
    crossing it" section. If the existing content's last line is torn (an
    interrupted previous write, no trailing newline), a newline is inserted
    before concatenating the new line, for the same reason
    :func:`_append_line` does: gluing onto a fragment would make the new
    record unparseable forever, not just skip the fragment once.

    Returns ``(dropped_records, dropped_fragments)`` — both ``0`` when the
    new line fit without trimming — see :func:`_trim_to_low_water`.
    """
    existing = b""
    if path.exists():
        existing = path.read_bytes()
    if existing and not existing.endswith(b"\n"):
        existing += b"\n"
    encoded = line.encode("utf-8") + b"\n"
    combined = existing + encoded
    dropped_records = 0
    dropped_fragments = 0
    if len(combined) > max_bytes:
        combined, dropped_records, dropped_fragments = _trim_to_low_water(combined, low_water_bytes)
    _atomic_write_bytes(path, combined)
    return dropped_records, dropped_fragments


def _probe_tail(path: Path) -> tuple[bool, bool]:
    """Whether the next append needs a leading newline, and whether the
    probe itself failed.

    Returns ``(needs_prefix, probe_error)``. A file that does not exist yet
    is not an error — there is no fragment to avoid — so ``(False, False)``.
    Any OTHER read failure (a file made writable-but-unreadable, mode
    ``0200``, by something else touching it) can never be read as "confirmed
    clean": that would risk gluing the next record onto an unread, possibly
    torn tail and losing it. So it is treated as dirty — ``needs_prefix``
    is ``True`` regardless — and reported back as a probe error so the
    caller can count it; see the module docstring's "an unreadable tail is
    treated as dirty" section.
    """
    try:
        with open(path, "rb") as handle:  # noqa: PTH123  # a raw byte peek, not text
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                return False, False
            handle.seek(-1, os.SEEK_END)
            return handle.read(1) != b"\n", False
    except FileNotFoundError:
        return False, False
    except OSError:
        return True, True


def _last_byte_is_newline_or_empty(path: Path) -> bool:
    """``True`` if *path* does not exist, is empty, or already ends in ``\\n``.

    ``False`` if the tail could not even be read — see :func:`_probe_tail`,
    which this is a thin boolean-only wrapper over (kept for existing
    callers; new code that also needs the probe-failure flag should call
    :func:`_probe_tail` directly).
    """
    needs_prefix, _probe_error = _probe_tail(path)
    return not needs_prefix


def _append_line(
    path: Path, line: str, *, fsync: bool, prefix_needed: Optional[bool] = None
) -> None:
    """A true ``O_APPEND`` write of exactly one JSONL line. Never reads or
    rewrites existing content — the CHEAP path, used for every write that
    stays under a log's bound (and always, for the unbounded ledger). Mode
    0600 regardless of umask.

    Prefixes the write with a newline when the file's current last byte is
    not already one, so a torn last line from an interrupted previous append
    is never glued to — see the module docstring's "a crash mid-append
    cannot glue" and "an unreadable tail is treated as dirty" sections.
    *prefix_needed*, when given, skips this function's own probe (the caller
    already ran :func:`_probe_tail` once, e.g. to fold into its size
    decision — see :meth:`_BoundedJsonlLog._append_or_rewrite`); when
    omitted, this function probes for itself.

    *fsync* decides whether this call durably syncs to disk before
    returning — see the module docstring's fsync policy section and
    :data:`LEDGER_FSYNC_PER_APPEND` / :data:`OPERATIONAL_LOG_FSYNC_PER_APPEND`
    / :data:`TRANSCRIPT_LOG_FSYNC_PER_APPEND`. Raises ``OSError`` on failure —
    callers decide how to degrade.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if prefix_needed is None:
        prefix_needed, _probe_error = _probe_tail(path)
    prefix = b"\n" if prefix_needed else b""
    encoded = prefix + (line + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, _PRIVATE_FILE_MODE)
    try:
        os.fchmod(fd, _PRIVATE_FILE_MODE)
        os.write(fd, encoded)
        if fsync:
            os.fsync(fd)
    finally:
        os.close(fd)


def _sweep_stale_temp_files(directory: Path) -> int:
    """Delete this module's own orphaned atomic-rewrite temp files. Never raises.

    Matches ONLY :data:`_TMP_FILE_RE` — this module's exact temp-file naming
    pattern — and only regular files, never directories or symlinks, never
    anything else found in *directory*. Returns the count removed, which is
    ``0`` when *directory* does not exist or nothing matched.
    """
    if not directory.is_dir():
        return 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if not _TMP_FILE_RE.match(entry.name):
            continue
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            entry.unlink()
        except OSError:
            continue
        else:
            removed += 1
    return removed
