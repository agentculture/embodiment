"""embodiment.daemon.state.logs — the operational log and the transcript log.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.

A record that cannot be JSON-serialized degrades, never raises
-------------------------------------------------------------------
``OperationalLog.write(event, **fields)`` accepts arbitrary keyword fields,
and nothing stopped a caller from passing something ``json.dumps`` cannot
encode (bytes, a custom object, ...) — that raised a bare ``TypeError``
straight out of an API this whole module promises never raises. The record
is now dropped, counted on ``write_errors`` naming the offending field(s)
and their TYPE (``bytes``, ``MyClass``, ...) — never ``repr()`` of the
value, which could itself carry exactly the kind of arbitrary or sensitive
payload this module elsewhere goes out of its way never to log.

A bounded buffer counts what it drops
-----------------------------------------
Trimming a full file is invisible unless something counts it: before this
addition, a rewrite that dropped 50 old records, or a single record too big
to ever fit (silently kept alone forever, exceeding the bound), left no
trace anywhere — ``write_errors`` stayed empty, ``status()`` showed nothing,
the ledger recorded nothing. Every :class:`_BoundedJsonlLog` (both
:class:`OperationalLog` and :class:`TranscriptLog` — one shared
implementation, one code path) now counts three things, in memory only,
never persisted, and surfaced through :meth:`_BoundedJsonlLog.status` and
therefore :meth:`DaemonState.status`:

* :attr:`~_BoundedJsonlLog.evicted_records` — the running total of prior
  records a trim has dropped, across every rewrite this instance has ever
  done.
* :attr:`~_BoundedJsonlLog.rewrites` — how many times the expensive rewrite
  path ran at all.
* :attr:`~_BoundedJsonlLog.oversize_records` — records whose own encoded size
  already exceeds *max_bytes*, so no trim could ever make room. These are now
  NEVER WRITTEN (previously kept alone, silently exceeding the configured
  bound — the opposite of what "the log never exceeds its configured size"
  promises) — each one is counted, and the first one on a given instance
  fires exactly ONE deduped :data:`OVERSIZE_RECORD_CODE` degradation through
  the existing ``on_degrade`` seam, carrying the byte count and the bound,
  never the record's own text (repeats after the first only bump the
  counter, mirroring the "degrade once" discipline :mod:`embodiment.events`
  already uses).

Counting costs nothing on the hot append path: the oversize check and the
size comparison that routes a write to append vs. rewrite are both already
in hand before any I/O (an encoded-length comparison and one ``stat()``, both
present before this addition), and the eviction count is a byproduct of a
rewrite that was already reading and rewriting the whole file — no extra file
read was added anywhere.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.daemon.state.constants import (
    OPERATIONAL_LOG_FSYNC_PER_APPEND,
    TRANSCRIPT_LOG_FSYNC_PER_APPEND,
)
from embodiment.daemon.state.jsonl import _BoundedJsonlLog


class OperationalLog(_BoundedJsonlLog):
    """The daemon's own bounded, rotating operational log.

    Carries structured events about the daemon's OWN operation — started,
    stopped, connected, degraded — never a transcript. Enforced structurally:
    a caller that wants to record a transcript line reaches for
    :class:`TranscriptLog` instead, a different file entirely.

    fsync policy: :data:`OPERATIONAL_LOG_FSYNC_PER_APPEND` (``False``) — see
    the module docstring's fsync policy section.
    """

    def __init__(
        self,
        path: Optional[str | Path],
        *,
        max_bytes: int,
        on_degrade: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        super().__init__(
            path,
            max_bytes=max_bytes,
            fsync=OPERATIONAL_LOG_FSYNC_PER_APPEND,
            on_degrade=on_degrade,
        )

    def write(self, event: str, **fields: Any) -> None:
        """Append one operational event. Never raises; see module docstring."""
        record: dict[str, Any] = {"ts": time.time(), "event": event}
        record.update(fields)
        self._write(record)


class TranscriptLog(_BoundedJsonlLog):
    """A private, size-bounded, per-session transcript log.

    The "session API" this module's own acceptance test writes a transcript
    through — see :meth:`DaemonState.open_transcript`. Bounded exactly like
    :class:`OperationalLog`, but always a distinct file, so a transcript can
    never end up inside the operational log no matter how either is used.

    fsync policy: :data:`TRANSCRIPT_LOG_FSYNC_PER_APPEND` (``False``) — see
    the module docstring's fsync policy section. This is the spoken-turn hot
    path the original defect (a full rewrite on every write) sat on.
    """

    def __init__(
        self,
        path: Optional[str | Path],
        *,
        max_bytes: int,
        on_degrade: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        super().__init__(
            path,
            max_bytes=max_bytes,
            fsync=TRANSCRIPT_LOG_FSYNC_PER_APPEND,
            on_degrade=on_degrade,
        )

    def write(self, role: str, text: str, **fields: Any) -> None:
        """Append one turn of spoken text. Never raises; see module docstring.

        *fields* carries per-turn facts a host wants beside the words —
        timings and record ids, for t21's acceptance criteria. They are
        merged into the record, and ``ts``/``role``/``text`` always win, so a
        caller cannot overwrite what the record IS. A value that cannot be
        JSON-encoded degrades exactly as an oversized or unencodable record
        already does: counted on ``write_errors``, never raised, and never
        ``repr``-ed into the log.

        Nothing here inspects what a field means. A caller that puts speech
        in one has written speech to the transcript log, which is what this
        file is for; a caller that puts speech in an OPERATIONAL log has made
        a mistake this module still cannot catch for them.
        """
        record: dict[str, Any] = {**fields, "ts": time.time(), "role": role, "text": text}
        self._write(record)
