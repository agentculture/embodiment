"""embodiment.daemon.state — the daemon's on-disk state: dir, bounded log, ledger.

Task t4 of the ``realtime-embodiment-app`` plan. This module is the one place
the background daemon touches disk before it touches anything else: it
resolves where the daemon's own files live, and it gives the rest of the
daemon three primitives to write through rather than each part inventing its
own file handling.

Three surfaces, and why they are three and not one
---------------------------------------------------
* :func:`resolve_state_dir` — an XDG state directory that never depends on the
  process's current working directory, so it resolves the same way whether
  the daemon is started from inside this repo, a colleague worktree, or a
  systemd unit with an unrelated cwd. Constraint from ``CLAUDE.md``'s
  "Privacy of the room": this repo commits ``.eidetic/memory/``, so anything
  the daemon writes for itself must default to a location that is provably
  outside any git working tree, never a path a ``cwd``-relative default could
  accidentally point back into a checkout.
* :class:`OperationalLog` — a size-bounded, rotating JSONL log of the
  daemon's own operational events (started, stopped, degraded, connected...).
  Bounded because a background process with no operator watching it must
  never be the reason a disk fills. It never carries transcript text — that is
  a discipline enforced by *keeping it a different file* from the one below,
  not by scanning strings for it, mirroring the shape of every other
  degrade-never-raise seam in this package (see :mod:`embodiment.events`).
* :class:`TranscriptLog` — the private, size-bounded, per-session transcript
  log the spec's retention rule calls for (``CLAUDE.md``: transcripts go to a
  private, size-bounded per-session log; audio -- page clips and room utterances
  -- is kept only by :mod:`embodiment.daemon.recordings`, d10/d11).
  :meth:`DaemonState.open_transcript` is the "session API" a caller
  reaches for one: a session's spoken turns land in their own bounded file
  under ``<state dir>/sessions/``, never in :class:`OperationalLog`.
  ``embodiment/session.py`` (plan task t11, not this one) is expected to
  build the full session lifecycle — context window, remembering — on top of
  this primitive; t4's job stops at "the write path exists, is bounded, and
  is a different file from the operational log."

Moved with their code into the sibling modules (``state`` re-exports every name, so
the import paths are unchanged): ``state_constants``, ``state_paths``, ``state_files``,
``state_jsonl``, ``state_ledger``, ``state_logs`` and ``state_daemon``. The sections
of this docstring that describe one mechanism now sit in the module that holds it.
"""

from __future__ import annotations

# isort: off
from embodiment.daemon.state_constants import DEFAULT_OPERATIONAL_LOG_MAX_BYTES  # noqa: F401
from embodiment.daemon.state_constants import DEFAULT_TRANSCRIPT_LOG_MAX_BYTES  # noqa: F401
from embodiment.daemon.state_constants import LEDGER_FILENAME  # noqa: F401
from embodiment.daemon.state_constants import LEDGER_FSYNC_PER_APPEND  # noqa: F401
from embodiment.daemon.state_constants import OPERATIONAL_LOG_FILENAME  # noqa: F401
from embodiment.daemon.state_constants import OPERATIONAL_LOG_FSYNC_PER_APPEND  # noqa: F401
from embodiment.daemon.state_constants import OVERSIZE_RECORD_CODE  # noqa: F401
from embodiment.daemon.state_constants import PERSISTENCE_STATUS_UNAVAILABLE  # noqa: F401
from embodiment.daemon.state_constants import SESSIONS_DIRNAME  # noqa: F401
from embodiment.daemon.state_constants import SESSION_ID_REJECTED_CODE  # noqa: F401
from embodiment.daemon.state_constants import STALE_TEMP_FILES_SWEPT_CODE  # noqa: F401
from embodiment.daemon.state_constants import STATE_DIR_ENV_VAR  # noqa: F401
from embodiment.daemon.state_constants import STATE_DIR_FALLBACK_CODE  # noqa: F401
from embodiment.daemon.state_constants import STATE_DIR_TIGHTENED_CODE  # noqa: F401
from embodiment.daemon.state_constants import TRANSCRIPT_LOG_FSYNC_PER_APPEND  # noqa: F401
from embodiment.daemon.state_constants import _LOW_WATER_RATIO, _PRIVATE_DIR_MODE  # noqa: F401
from embodiment.daemon.state_constants import _PRIVATE_FILE_MODE, _SESSION_ID_MAX_LEN  # noqa: F401
from embodiment.daemon.state_constants import _SESSION_ID_RE, _TMP_FILE_RE  # noqa: F401
from embodiment.daemon.state_paths import _PATH_LOCKS, _PATH_LOCKS_GUARD  # noqa: F401
from embodiment.daemon.state_paths import _bootstrap_fallback_dir  # noqa: F401
from embodiment.daemon.state_paths import _ensure_private_dir, _lock_for_path  # noqa: F401
from embodiment.daemon.state_paths import _owner_tag, _recheck_after_create  # noqa: F401
from embodiment.daemon.state_paths import _safe_session_name, _secure_fallback_dir  # noqa: F401
from embodiment.daemon.state_paths import candidate_state_dirs, ensure_private_dir  # noqa: F401
from embodiment.daemon.state_paths import resolve_fallback_state_dir  # noqa: F401
from embodiment.daemon.state_paths import resolve_state_dir  # noqa: F401
from embodiment.daemon.state_files import _append_line, _atomic_write_bytes  # noqa: F401
from embodiment.daemon.state_files import _bounded_rewrite_append  # noqa: F401
from embodiment.daemon.state_files import _last_byte_is_newline_or_empty, _probe_tail  # noqa: F401
from embodiment.daemon.state_files import _sweep_stale_temp_files, _trim_to_low_water  # noqa: F401
from embodiment.daemon.state_files import atomic_write_bytes  # noqa: F401
from embodiment.daemon.state_ledger import DegradationLedger, DegradationRecord  # noqa: F401
from embodiment.daemon.state_jsonl import _BoundedJsonlLog, _write_error_status  # noqa: F401
from embodiment.daemon.state_logs import OperationalLog, TranscriptLog  # noqa: F401
from embodiment.daemon.state_daemon import DaemonState  # noqa: F401

# isort: on

__all__ = [
    "STATE_DIR_ENV_VAR",
    "DEFAULT_OPERATIONAL_LOG_MAX_BYTES",
    "DEFAULT_TRANSCRIPT_LOG_MAX_BYTES",
    "OPERATIONAL_LOG_FILENAME",
    "LEDGER_FILENAME",
    "SESSIONS_DIRNAME",
    "STATE_DIR_FALLBACK_CODE",
    "STATE_DIR_TIGHTENED_CODE",
    "SESSION_ID_REJECTED_CODE",
    "STALE_TEMP_FILES_SWEPT_CODE",
    "OVERSIZE_RECORD_CODE",
    "PERSISTENCE_STATUS_UNAVAILABLE",
    "LEDGER_FSYNC_PER_APPEND",
    "OPERATIONAL_LOG_FSYNC_PER_APPEND",
    "TRANSCRIPT_LOG_FSYNC_PER_APPEND",
    "resolve_state_dir",
    "resolve_fallback_state_dir",
    "candidate_state_dirs",
    "DegradationRecord",
    "DegradationLedger",
    "OperationalLog",
    "TranscriptLog",
    "DaemonState",
]


# ── one lock per resolved path, process-wide ────────────────────────────────


# ── directory privacy ────────────────────────────────────────────────────────


# ── session ids are untrusted input ─────────────────────────────────────────


# ── shared disk helpers ─────────────────────────────────────────────────────


# ── the degradation ledger ──────────────────────────────────────────────────


# ── bounded rotating logs ───────────────────────────────────────────────────


# ── the daemon's whole state surface ────────────────────────────────────────
