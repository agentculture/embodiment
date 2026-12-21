"""embodiment.daemon.state.daemon — the daemon's state object.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.

Session ids are untrusted input
-----------------------------------
:meth:`DaemonState.open_transcript` will eventually be reached from network
clients (a browser tab, a robot relay) supplying their own session id, so a
session id is treated as adversarial: :func:`_safe_session_name` accepts only
a conservative filename charset, rejects anything else, and derives a
deterministic replacement name from a hash of the rejected id — never the id
itself — so a rejection can be recorded without ever writing untrusted text
to disk. The resolved path is additionally checked to stay inside the
sessions directory before use (belt-and-suspenders: the charset already makes
escape structurally impossible, but the check is there rather than trusted).
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon.state.constants import (
    DEFAULT_OPERATIONAL_LOG_MAX_BYTES,
    DEFAULT_TRANSCRIPT_LOG_MAX_BYTES,
    LEDGER_FILENAME,
    OPERATIONAL_LOG_FILENAME,
    PERSISTENCE_STATUS_UNAVAILABLE,
    SESSION_ID_REJECTED_CODE,
    SESSIONS_DIRNAME,
    STALE_TEMP_FILES_SWEPT_CODE,
    STATE_DIR_FALLBACK_CODE,
    STATE_DIR_TIGHTENED_CODE,
)
from embodiment.daemon.state.files import _sweep_stale_temp_files
from embodiment.daemon.state.jsonl import _write_error_status
from embodiment.daemon.state.ledger import DegradationLedger
from embodiment.daemon.state.logs import OperationalLog, TranscriptLog
from embodiment.daemon.state.paths import (
    _bootstrap_fallback_dir,
    _ensure_private_dir,
    _safe_session_name,
    resolve_state_dir,
)


class DaemonState:
    """The daemon's state directory plus its operational log and ledger.

    Construction never raises. If the preferred state directory cannot be
    created at all (an ``OSError`` — permissions, a path component that is a
    plain file, a read-only filesystem), it falls back to
    :func:`resolve_fallback_state_dir` (or, if that is itself unsafe, a
    random temp directory) and records exactly one degradation once the
    fallback directory is up, so ``status()`` shows the transition rather
    than hiding it. If even that fails — the system temp directory is itself
    missing or unwritable — construction still never raises: it enters
    no-persistence mode (:attr:`persistent` is ``False``; see the module
    docstring's "no persistence at all" section), a fully working object
    whose logs and ledger simply drop every write and count it.

    Construction also sweeps the state directory for this module's own
    orphaned atomic-rewrite temp files (a previous process killed mid-write)
    and records one degradation naming the count when it finds any — see
    :func:`_sweep_stale_temp_files`.

    :meth:`open_transcript` is IDEMPOTENT per ``session_id``: a second call
    for the same id returns the identical :class:`TranscriptLog` object the
    first call did, never a second independent instance on the same file —
    see the module docstring's "one lock per PATH, process-wide" section for
    why two instances on one path was a real defect, not just wasted memory.
    """

    def __init__(
        self,
        state_dir: Optional[str | Path] = None,
        *,
        operational_log_max_bytes: int = DEFAULT_OPERATIONAL_LOG_MAX_BYTES,
        transcript_log_max_bytes: int = DEFAULT_TRANSCRIPT_LOG_MAX_BYTES,
    ) -> None:
        self._transcript_log_max_bytes = transcript_log_max_bytes
        #: session_id -> the ONE TranscriptLog ever handed out for it by
        #: this DaemonState instance. Guarded by ``_transcripts_lock``, a
        #: separate lock from the per-path write lock (:func:`_lock_for_path`)
        #: — this one only ever guards the cache dict itself.
        self._transcripts: dict[str, TranscriptLog] = {}
        self._transcripts_lock = threading.Lock()
        preferred = resolve_state_dir(state_dir)
        self.dir, used_fallback, detail = self._ensure_dir(preferred)

        #: Only non-``None`` in no-persistence mode; explains why. Surfaced
        #: by :meth:`status` as ``persistence_detail``.
        self._persistence_detail: Optional[str] = detail if self.dir is None else None

        operational_log_path = self.dir / OPERATIONAL_LOG_FILENAME if self.dir is not None else None
        ledger_path = self.dir / LEDGER_FILENAME if self.dir is not None else None
        self.operational_log = OperationalLog(
            operational_log_path, max_bytes=operational_log_max_bytes
        )
        self.ledger = DegradationLedger(ledger_path)

        if detail is not None:
            code = STATE_DIR_FALLBACK_CODE if used_fallback else STATE_DIR_TIGHTENED_CODE
            self.ledger.append(code, detail)

        if self.dir is not None:
            swept = _sweep_stale_temp_files(self.dir) + _sweep_stale_temp_files(
                self.dir / SESSIONS_DIRNAME
            )
            if swept:
                self.ledger.append(
                    STALE_TEMP_FILES_SWEPT_CODE,
                    f"removed {swept} orphaned temp file(s) left by a previous unclean death",
                )

    @property
    def persistent(self) -> bool:
        """``False`` in no-persistence mode — see the module docstring."""
        return self.dir is not None

    @staticmethod
    def _ensure_dir(preferred: Path) -> tuple[Optional[Path], bool, Optional[str]]:
        """Create+secure *preferred*, or fall back. Never raises.

        Returns ``(dir_in_use, used_fallback, detail)``; *detail* is ``None``
        only on the fully silent happy path. ``dir_in_use`` is ``None`` only
        when no directory — preferred or fallback — could be created at all
        (the module docstring's "no persistence at all" floor).
        """
        detail = _ensure_private_dir(preferred)
        if detail is None:
            return preferred, False, None
        if not detail.startswith("could not create"):
            # It exists and is usable; only its permissions needed a note.
            return preferred, False, detail
        fallback, fallback_detail = _bootstrap_fallback_dir()
        combined = f"could not use {preferred} ({detail}); {fallback_detail}"
        return fallback, True, combined

    def open_transcript(self, session_id: str, *, max_bytes: Optional[int] = None) -> TranscriptLog:
        """The session API: a bounded, private transcript log for *session_id*.

        Lives under ``<state dir>/sessions/<safe name>.jsonl`` — always a
        different file from :attr:`operational_log`. *session_id* is treated
        as untrusted input (see :func:`_safe_session_name`): anything outside
        a conservative charset is replaced by a deterministic, hash-derived
        name and recorded as one degradation naming only the hash, never the
        rejected id. The resolved path is asserted to stay inside the
        sessions directory before use.

        IDEMPOTENT per *session_id*: a second call for the same id returns
        the SAME :class:`TranscriptLog` object as the first (cached on this
        instance), never a second independent one on the same file — see the
        module docstring's "one lock per PATH, process-wide" section for why
        that used to be a real defect. *max_bytes* is honoured only on the
        FIRST call for a given *session_id*; a later call with a different
        value is silently ignored in favor of the cached instance (session
        ids are expected to be daemon-chosen, so a caller passing a second,
        different bound is not treated as an error worth degrading over).

        In no-persistence mode (:attr:`persistent` is ``False``) this returns
        a working :class:`TranscriptLog` that drops every write and counts it
        on ``write_errors``, exactly like every other write path in that mode
        — no caller needs a ``None`` check.

        A valid session id is used **verbatim** as a filename stem, with no
        case normalisation: on a case-insensitive filesystem (the default on
        macOS and Windows, not Linux), ``"abc"`` and ``"ABC"`` resolve to the
        same transcript file. Session ids are expected to be generated by the
        daemon itself (not chosen by whoever is talking to it), so this is
        noted rather than guarded against.
        """
        with self._transcripts_lock:
            cached = self._transcripts.get(session_id)
            if cached is not None:
                return cached
            transcript = self._open_transcript_uncached(session_id, max_bytes=max_bytes)
            self._transcripts[session_id] = transcript
            return transcript

    def _open_transcript_uncached(
        self, session_id: str, *, max_bytes: Optional[int]
    ) -> TranscriptLog:
        """The actual construction :meth:`open_transcript` caches. Called
        with ``_transcripts_lock`` held, exactly once per *session_id*.
        """
        bound = self._transcript_log_max_bytes if max_bytes is None else max_bytes
        if self.dir is None:
            return TranscriptLog(None, max_bytes=bound)

        sessions_dir = self.dir / SESSIONS_DIRNAME
        dir_detail = _ensure_private_dir(sessions_dir)
        if dir_detail is not None:
            self.ledger.append(STATE_DIR_TIGHTENED_CODE, f"{SESSIONS_DIRNAME} dir: {dir_detail}")

        safe_name, rejection = _safe_session_name(session_id)
        if rejection is not None:
            self.ledger.append(SESSION_ID_REJECTED_CODE, rejection)

        resolved_sessions_dir = sessions_dir.resolve()
        path = (sessions_dir / f"{safe_name}.jsonl").resolve()
        if not path.is_relative_to(resolved_sessions_dir):
            # Structurally unreachable given _safe_session_name's charset,
            # but checked rather than trusted — see the module docstring.
            digest = hashlib.sha256(safe_name.encode("utf-8")).hexdigest()[:16]
            path = (resolved_sessions_dir / f"contained-{digest}.jsonl").resolve()
            self.ledger.append(
                SESSION_ID_REJECTED_CODE, f"resolved outside sessions dir (hash {digest})"
            )

        return TranscriptLog(path, max_bytes=bound)

    def status(self) -> dict[str, Any]:
        """A snapshot ``status`` can render: dir, log size, ledger summary.

        Every log's write-failure count and most recent write error (a
        filesystem exception's type and message, never transcript text) ride
        along, so a log that has silently stopped persisting is visible here
        rather than looking healthy. In no-persistence mode ``state_dir`` is
        ``None`` and ``persistence``/``persistence_detail`` explain why,
        rather than a state dir that looks merely empty.

        ``operational_log`` also carries ``evicted_records``, ``rewrites``
        and ``oversize_records`` — see :meth:`_BoundedJsonlLog.status` and
        the module docstring's "a bounded buffer counts what it drops"
        section; a trim that silently dropped old operational history, or an
        oversized record silently kept forever, would otherwise be invisible
        here.
        """
        if self.dir is None:
            return {
                "state_dir": None,
                "persistence": PERSISTENCE_STATUS_UNAVAILABLE,
                "persistence_detail": self._persistence_detail,
                "operational_log": {
                    "path": None,
                    "size_bytes": None,
                    "max_bytes": self.operational_log.max_bytes,
                    **self.operational_log.status(),
                },
                "ledger": {
                    "path": None,
                    "count": 0,
                    "last": None,
                    **_write_error_status(self.ledger.write_errors),
                },
            }
        try:
            log_size = self.operational_log.path.stat().st_size
        except OSError:
            log_size = None
        return {
            "state_dir": str(self.dir),
            "operational_log": {
                "path": str(self.operational_log.path),
                "size_bytes": log_size,
                "max_bytes": self.operational_log.max_bytes,
                **self.operational_log.status(),
            },
            "ledger": {
                **self.ledger.status(),
                **_write_error_status(self.ledger.write_errors),
            },
        }
