"""embodiment.daemon.state_paths — where the daemon's files live, and the private directories.

Moved out of ``embodiment.daemon.state`` unchanged; ``state`` re-exports every name.

Privacy, on disk, regardless of umask
-----------------------------------------
Every directory this module creates for its own exclusive use (the state
directory, ``sessions/``) is forced to mode ``0700``; every file it writes
(operational log, ledger, transcript, and the temp file the bounded logs'
atomic rewrite uses before ``os.replace``) is forced to mode ``0600``. Both
are enforced with an explicit ``chmod``/``fchmod`` rather than trusted to the
``mode=`` argument of ``mkdir``/``open`` alone, because that argument is
itself masked by the process umask and a permissive umask (``0022`` is a
common default) would otherwise leave transcripts of a private conversation
group- or world-readable.

The state-directory fallback is deterministic and guarded
---------------------------------------------------------------
If the preferred state directory cannot be created at all, the daemon falls
back to :func:`resolve_fallback_state_dir` — ``<tempdir>/embodiment-state-<uid>``
— rather than a randomly-named temp directory. A random name would be
unfindable by a second process (a separate ``embodiment status`` invocation
resolving the normal path would see nothing and wrongly report "stopped" —
exactly the confusion this module exists to prevent); a deterministic,
per-owner name lets :func:`candidate_state_dirs` hand a reader the same
directory a writer would have fallen back to. A predictable name in a shared
temp directory is also an attack surface, so it is never used blindly: a
pre-existing symlink at that name, or a pre-existing directory owned by
another uid, is refused (never raised, only recorded) and a last-resort
randomly-named directory is used instead.

Never raise, record instead (C3)
-----------------------------------
No public method here raises for an environment problem (a missing
directory, a permission error, a full disk). Every disk operation is guarded
by a narrow ``except OSError`` (never a bare or ``Exception``-wide catch —
see ``tests/test_no_silent_degradation.py``'s AST scan, which this module
must never need an allow-list entry from) and every failure is *recorded*,
never swallowed: on the bounded logs and the ledger it lands in
``write_errors`` and :meth:`DaemonState.status` reports each log's error
count and most recent error (type and message — filesystem detail, never
transcript text); on :class:`DaemonState` itself, a state-directory bootstrap
failure or an unsafe fallback falls back further and writes exactly one
ledger entry per transition, so a host reading ``status()`` can see it
happened.

The floor: no persistence at all
------------------------------------
Even the last-resort fallback (:func:`resolve_fallback_state_dir`, or —
refused — a fresh ``tempfile.mkdtemp()``) can fail: a missing or unwritable
system temp directory is possible, however rare. That case must still never
raise out of :class:`DaemonState`'s constructor, so it is not an error path,
it is a MODE: when no directory could be created anywhere, ``self.dir`` is
``None``, :attr:`DaemonState.operational_log` and :attr:`DaemonState.ledger`
are still real, working objects — every write to either is simply dropped
and counted on ``write_errors`` — and :meth:`DaemonState.open_transcript`
still returns a working (dropping) :class:`TranscriptLog`. Nothing a caller
holds ever needs a ``None`` check to stay in the "never raise" contract.
:meth:`DaemonState.status` reports ``state_dir: None`` and a
``persistence_detail`` naming why, rather than a state dir that silently
looks empty and healthy.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon.state_constants import (
    _PRIVATE_DIR_MODE,
    _SESSION_ID_MAX_LEN,
    _SESSION_ID_RE,
    STATE_DIR_ENV_VAR,
)

#: Guards :data:`_PATH_LOCKS` itself — never held for longer than a dict
#: lookup/insert.
_PATH_LOCKS_GUARD = threading.Lock()


#: ``resolved path -> the lock every writer on that path shares``. See the
#: module docstring's "one lock per PATH, process-wide" section. Grows by at
#: most a handful of entries over a process's life; never pruned (per-process
#: state directory paths are few and this module does not churn them).
_PATH_LOCKS: dict[Path, threading.Lock] = {}


def _lock_for_path(path: Path) -> threading.Lock:
    """The process-wide lock every ``_BoundedJsonlLog``/``DegradationLedger``
    instance on *path* shares. See the module docstring's "one lock per PATH,
    process-wide" section for why a per-instance lock was not enough.
    """
    resolved = path.resolve()
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[resolved] = lock
        return lock


def resolve_state_dir(override: Optional[str | Path] = None) -> Path:
    """Resolve the daemon's state directory. Never consults the cwd.

    Precedence, highest first:

    1. *override* — an explicit argument (a CLI flag, or a test's ``tmp_path``).
    2. the ``EMBODIMENT_STATE_DIR`` environment variable — the test seam.
    3. ``XDG_STATE_HOME`` (``<XDG_STATE_HOME>/embodiment``), the XDG base
       directory spec's own override.
    4. ``~/.local/state/embodiment``, the XDG default.

    Every one of these bases is either an explicit absolute path or resolved
    from the home directory / an environment variable — none of them reads
    the process's current working directory — so the result is the same
    directory regardless of where the daemon happens to have been started
    from, including from inside this git repository.
    """
    if override is not None:
        base = Path(override)
    else:
        env_override = os.environ.get(STATE_DIR_ENV_VAR)
        if env_override:
            base = Path(env_override)
        else:
            xdg_state_home = os.environ.get("XDG_STATE_HOME")
            if xdg_state_home:
                base = Path(xdg_state_home) / "embodiment"
            else:
                base = Path.home() / ".local" / "state" / "embodiment"
    return base.expanduser().resolve()


def _owner_tag() -> str:
    """A stable per-OS-user token for the fallback directory's name."""
    uid_fn = getattr(os, "getuid", None)
    return str(uid_fn()) if uid_fn is not None else "shared"


def resolve_fallback_state_dir() -> Path:
    """The deterministic fallback used when the preferred dir is unusable.

    Same directory every time for the same OS user (``<tempdir>/embodiment-
    state-<uid>``), so a separate process — a later ``embodiment status`` —
    can find a daemon that fell back to it during bootstrap, which a
    randomly-named temp directory never could.
    """
    return (Path(tempfile.gettempdir()) / f"embodiment-state-{_owner_tag()}").resolve()


def candidate_state_dirs(override: Optional[str | Path] = None) -> list[Path]:
    """Every directory a reader should check, in the order a writer would use them.

    ``embodiment status`` (plan task t5, not this one) resolves the normal
    state dir first; if that shows nothing, this is where it looks next.
    """
    return [resolve_state_dir(override), resolve_fallback_state_dir()]


def _state() -> Any:
    """The ``state`` module, looked up at call time so a patch of its names lands."""
    from embodiment.daemon import state

    return state


def _ensure_private_dir(path: Path) -> Optional[str]:
    """Ensure *path* exists and is mode 0700 (owner rwx only). Never raises.

    Returns a human-readable detail when something departed from the silent
    happy path: could not create it at all; a pre-existing directory had to
    be tightened; or tightening itself failed. Returns ``None`` on the fully
    silent happy path — created fresh (whatever the umask left it at is
    corrected without comment) or already existed at exactly 0700.
    """
    pre_existing = path.is_dir()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"could not create {path}: {type(exc).__name__}: {exc}"
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as exc:
        return f"could not stat {path} after creating it: {type(exc).__name__}: {exc}"
    if mode == _PRIVATE_DIR_MODE:
        return None
    try:
        os.chmod(path, _PRIVATE_DIR_MODE)
    except OSError as exc:
        return (
            f"could not tighten permissions on {path} (was {oct(mode)}): "
            f"{type(exc).__name__}: {exc}"
        )
    if pre_existing:
        return f"tightened pre-existing {path} from {oct(mode)} to {oct(_PRIVATE_DIR_MODE)}"
    return None


# Public alias: the ingest spool reuses this helper instead of copying it.
ensure_private_dir = _ensure_private_dir


def _secure_fallback_dir(path: Path) -> tuple[bool, Optional[str]]:
    """Validate and secure a candidate fallback directory. Never raises.

    A predictable name in a shared temp directory is an attack surface: a
    symlink planted at that name, or a pre-existing directory owned by
    someone else, is refused rather than written through — checked BEFORE
    :func:`_ensure_private_dir` creates/chmods it, and again AFTER, closing
    the window between the two: another actor in a shared temp directory
    could in principle swap the path for a symlink in between (the reviewer's
    analysis is that today's ``chmod``-based creation happens to fail safely
    across that window too, but this makes it safe BY CONSTRUCTION rather
    than by accident of ``chmod`` semantics). Returns ``(usable, detail)`` —
    *detail* is ``None`` only on the fully silent path (freshly created,
    nothing to note, re-check confirms it).
    """
    if path.is_symlink():
        return False, f"refusing fallback dir {path}: it is a symlink"
    if path.exists():
        if not path.is_dir():
            return False, f"refusing fallback dir {path}: exists and is not a directory"
        try:
            owner = path.stat().st_uid
        except OSError as exc:
            return False, f"refusing fallback dir {path}: could not stat it: {exc}"
        uid_fn = getattr(os, "getuid", None)
        if uid_fn is not None and owner != uid_fn():
            return False, f"refusing fallback dir {path}: owned by uid {owner}, not us"
    detail = _state()._ensure_private_dir(path)
    if detail is not None and detail.startswith("could not create"):
        return False, detail
    return _recheck_after_create(path, detail)


def _recheck_after_create(path: Path, detail: Optional[str]) -> tuple[bool, Optional[str]]:
    """The re-check half of :func:`_secure_fallback_dir`: trust nothing handed
    back by ``_ensure_private_dir`` — look at the path again with ``lstat``.
    """
    try:
        st = os.lstat(path)
    except OSError as exc:
        return False, f"refusing fallback dir {path}: could not lstat it after creating: {exc}"
    if stat.S_ISLNK(st.st_mode):
        return False, f"refusing fallback dir {path}: became a symlink after creation"
    if not stat.S_ISDIR(st.st_mode):
        return False, f"refusing fallback dir {path}: is not a directory after creation"
    uid_fn = getattr(os, "getuid", None)
    if uid_fn is not None and st.st_uid != uid_fn():
        return False, f"refusing fallback dir {path}: owned by uid {st.st_uid} after creation"
    mode = stat.S_IMODE(st.st_mode)
    if mode != _PRIVATE_DIR_MODE:
        return False, f"refusing fallback dir {path}: mode {oct(mode)} after creation, not 0700"
    return True, detail


def _bootstrap_fallback_dir() -> tuple[Optional[Path], str]:
    """The deterministic fallback, or — refused/unusable — a fresh random one.

    Never raises. Returns ``(dir_in_use, detail)``; *detail* is always
    non-empty, because falling back at all is itself worth one degradation
    record even when the fallback directory itself needed no repair.
    ``dir_in_use`` is ``None`` only when even a freshly, randomly named
    directory could not be created — the system temp directory itself is
    missing or unwritable — the floor described in the module docstring's
    "no persistence at all" section.
    """
    candidate = resolve_fallback_state_dir()
    usable, detail = _secure_fallback_dir(candidate)
    if usable:
        return candidate, detail or f"using deterministic fallback {candidate}"
    try:
        random_dir = Path(tempfile.mkdtemp(prefix="embodiment-state-fallback-"))
    except OSError as exc:
        combined = (
            f"{detail}; could not create a random fallback either: {type(exc).__name__}: {exc}"
        )
        return None, combined
    try:
        os.chmod(random_dir, _PRIVATE_DIR_MODE)
    except OSError:
        pass  # mkdtemp already creates at 0700; this is only a defensive re-assert
    combined = f"{detail}; using a random, unfindable fallback instead: {random_dir}"
    return random_dir, combined


def _safe_session_name(session_id: str) -> tuple[str, Optional[str]]:
    """A filesystem-safe stem for *session_id*, plus a rejection detail if any.

    Only a conservative charset is accepted (``[A-Za-z0-9._-]``, length
    capped, never a bare ``.``/``..``, never a leading dot) so the resulting
    filename can never contain a path separator or a traversal segment.
    Anything else is replaced by a deterministic name derived from a hash of
    the rejected id — never the id itself, which may be adversarial or
    sensitive — so the caller can record ONE degradation without ever
    writing untrusted text to disk.
    """
    digest = hashlib.sha256(session_id.encode("utf-8", errors="surrogateescape")).hexdigest()[:16]
    fallback = f"invalid-{digest}"
    if not session_id:
        return fallback, f"empty session id (hash {digest})"
    if len(session_id) > _SESSION_ID_MAX_LEN:
        return fallback, f"session id too long: {len(session_id)} chars (hash {digest})"
    if session_id in (".", ".."):
        return fallback, f"session id is a path segment (hash {digest})"
    if session_id.startswith("."):
        return fallback, f"session id has a leading dot (hash {digest})"
    if not _SESSION_ID_RE.match(session_id):
        return fallback, f"session id has disallowed characters (hash {digest})"
    return session_id, None
