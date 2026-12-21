"""embodiment.daemon.state.constants — the constants of the daemon state.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.
"""

from __future__ import annotations

import re

#: The test/override seam. Read only when *override* is not passed explicitly
#: to :func:`resolve_state_dir` or :class:`DaemonState`.
STATE_DIR_ENV_VAR = "EMBODIMENT_STATE_DIR"


#: 1 MiB. Generous enough for a busy day of operational events, small enough
#: that an unattended daemon never turns a forgotten process into a full disk.
DEFAULT_OPERATIONAL_LOG_MAX_BYTES = 1_000_000


#: Same bound, applied per session rather than per daemon lifetime.
DEFAULT_TRANSCRIPT_LOG_MAX_BYTES = 1_000_000


OPERATIONAL_LOG_FILENAME = "embodiment.log"


LEDGER_FILENAME = "degradations.jsonl"


SESSIONS_DIRNAME = "sessions"


#: The degradation code :class:`DaemonState` records when it could not create
#: or use its preferred state directory and fell back to a temporary one.
STATE_DIR_FALLBACK_CODE = "state-dir-fallback"


#: Recorded when a directory this module owns existed but was more open than
#: 0700 and had to be (or could not be) tightened.
STATE_DIR_TIGHTENED_CODE = "state-dir-permissions-tightened"


#: Recorded when a caller-supplied session id was rejected by
#: :func:`_safe_session_name` and a derived name was used instead.
SESSION_ID_REJECTED_CODE = "session-id-rejected"


#: Recorded once, with a count, when construction finds and removes orphaned
#: atomic-rewrite temp files left by a previous unclean death.
STALE_TEMP_FILES_SWEPT_CODE = "stale-temp-files-swept"


#: Recorded via ``on_degrade``, ONCE per :class:`_BoundedJsonlLog` instance no
#: matter how many times it recurs (deduped — see :attr:`_BoundedJsonlLog.
#: oversize_records` for the running count), when a single record's own
#: encoded size already exceeds the log's *max_bytes* on its own. The record
#: is never written. Detail carries the record's byte count and the bound —
#: never the record's own text.
OVERSIZE_RECORD_CODE = "state-record-exceeds-bound"


#: The value :meth:`DaemonState.status` reports for ``persistence`` when no
#: directory — preferred or any fallback — could be created at all.
PERSISTENCE_STATUS_UNAVAILABLE = "unavailable"


#: Filesystem modes enforced regardless of the process umask.
_PRIVATE_DIR_MODE = 0o700


_PRIVATE_FILE_MODE = 0o600


#: The degradation ledger IS the crash record — every append is durably
#: fsync'd before returning. See the module docstring's fsync policy section.
LEDGER_FSYNC_PER_APPEND = True


#: The operational log and the transcript log are not the crash record; an
#: append without fsync still survives a process crash (already in the
#: kernel's page cache) and only loses its unflushed tail to an OS crash or
#: power loss. Not fsyncing removes a syscall from every write on these two
#: logs, one of which (the transcript) sits on the spoken-turn hot path.
OPERATIONAL_LOG_FSYNC_PER_APPEND = False


TRANSCRIPT_LOG_FSYNC_PER_APPEND = False


#: When an append would cross *max_bytes*, the rewrite trims down to this
#: FRACTION of the bound rather than to the bound itself. Trimming to exactly
#: *max_bytes* would make the very next write cross it again immediately —
#: a full rewrite on nearly every write once a log is full, the same cost
#: this fix exists to remove, just relocated to the boundary. 0.75 is chosen
#: (not measured) as a middle ground: it frees 25% of the bound's byte
#: budget as headroom, which for this module's small (tens-to-low-hundreds
#: of bytes) JSONL records buys hundreds of subsequent plain appends before
#: the next rewrite, while still keeping at least 75% of the configured
#: window of history immediately after a trim.
_LOW_WATER_RATIO = 0.75


#: The exact shape of a temp file :func:`_atomic_write_bytes` creates:
#: ``.<original filename>.<random token>.tmp``. Deliberately specific — a
#: leading dot, a literal ``.tmp`` suffix, and an alphanumeric middle token
#: with no dots of its own — so :func:`_sweep_stale_temp_files` can never
#: mistake an unrelated dotfile (``.gitignore``, a editor swap file, ...) for
#: one of ours.
#: ``re.ASCII`` keeps ``\w`` to the token charset this module actually
#: writes; unflagged it would match any Unicode letter and widen the sweep.
_TMP_FILE_RE = re.compile(r"^\..+\.\w+\.tmp$", re.ASCII)


#: Session ids are accepted only in this conservative filename charset —
#: letters, digits, dot, underscore, hyphen — which structurally cannot
#: contain a path separator or a ``..`` traversal segment once a leading dot
#: is also rejected (see :func:`_safe_session_name`).
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


_SESSION_ID_MAX_LEN = 200
