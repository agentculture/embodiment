"""Writing the install secret and the inlet credential to disk, and repairing an unusable file."""

from __future__ import annotations

import os
import secrets
import stat
import time
from pathlib import Path
from typing import Optional

from embodiment.http.guard_constants import (
    CREATE_ATTEMPTS,
    LOCK_SUFFIX,
    MAX_SECRET_BYTES,
    MIN_SECRET_CHARS,
    REPAIR_POLL_S,
    SECRET_CREATED_CODE,
    SECRET_ENTROPY_BYTES,
    SECRET_TIGHTENED_CODE,
    SECRET_UNPERSISTED_CODE,
    SECRET_UNREADABLE_CODE,
)
from embodiment.http.guard_types import InstallSecret
from embodiment.safe_reason import describe_exception


def _generate() -> str:
    return secrets.token_urlsafe(SECRET_ENTROPY_BYTES)


def _read_existing(path: Path) -> tuple[Optional[str], Optional[str], str]:
    """``(secret, code, detail)`` for a secret file that may or may not exist.

    A symlink is refused rather than followed (``O_NOFOLLOW``): the state
    directory is 0700, but a file planted there before the daemon first ran —
    or a shared-temp fallback — must not turn into "read whatever that points
    at". A file owned by someone else is refused for the same reason.
    """
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None, None, ""
    except OSError as exc:
        return (
            None,
            SECRET_UNREADABLE_CODE,
            f"could not read the install secret file: {describe_exception(exc)}",
        )
    try:
        info = os.fstat(handle)
        uid = getattr(os, "getuid", None)
        if uid is not None and info.st_uid != uid():
            return (
                None,
                SECRET_UNREADABLE_CODE,
                "the install secret file is owned by another user; refusing to read it",
            )
        raw = os.read(handle, MAX_SECRET_BYTES)
        mode = stat.S_IMODE(info.st_mode)
    except OSError as exc:
        return (
            None,
            SECRET_UNREADABLE_CODE,
            f"could not read the install secret file: {describe_exception(exc)}",
        )
    finally:
        os.close(handle)

    secret = raw.decode("utf-8", "replace").strip()
    if len(secret) < MIN_SECRET_CHARS:
        return None, None, ""
    if mode != 0o600:
        try:
            os.chmod(path, 0o600)
        except OSError as exc:
            return (
                secret,
                SECRET_TIGHTENED_CODE,
                f"the install secret file is {oct(mode)} and could not be tightened: "
                f"{describe_exception(exc)}",
            )
        return (
            secret,
            SECRET_TIGHTENED_CODE,
            f"tightened the install secret file from {oct(mode)} to 0o600",
        )
    return secret, None, ""


def _create(path: Path) -> InstallSecret:
    """Publish a fresh secret ATOMICALLY, or degrade to an in-memory one.

    The obvious shape — ``O_CREAT|O_EXCL`` on the real path, then write —
    leaves a window in which the file exists and is **empty**. A second daemon
    starting inside that window finds a file, reads nothing usable from it,
    and replaces it; the first is then serving a secret that is no longer on
    disk, and every client that re-reads the file is refused. Measured with 24
    concurrent callers on a fresh state dir: **4 different secrets** came
    back. The window was always there — round 3's ``lstat`` fast path merely
    made the callers arrive closer together and turned it from rare into
    reproducible, which is a good argument for treating a concurrency probe
    that passes as weak evidence.

    Two mechanisms, one per case:

    * **No file yet** — the secret is written to a private temporary sibling,
      flushed, and linked into place with ``os.link``, which refuses to
      clobber exactly like ``O_EXCL`` but publishes the **complete** file. A
      racer sees either no file or a whole one, so every loser reads the
      winner's secret and all of them converge.
    * **A file that no daemon could authenticate with** (a truncated write, a
      crash fragment) — replacing it cannot be done by everyone at once, so
      one daemon takes a lock and the others wait for it and re-read. See
      :func:`_repair_unusable`.
    """
    fresh = _generate()
    for _attempt in range(CREATE_ATTEMPTS):
        published = _publish(path, fresh, clobber=False)
        if published is not None:
            return published

        existing, code, detail = _read_existing(path)
        if existing is not None:
            return InstallSecret(
                secret=existing, path=path, created=False, persisted=True, code=code, detail=detail
            )

        repaired = _repair_unusable(path, fresh)
        if repaired is not None:
            return repaired

        waited = _await_usable(path)
        if waited is not None:
            return waited

        # Whoever held the lock never finished — it died mid-repair, or the
        # lock is left over from a previous crash. Steal it and go round once.
        _unlink(path.with_name(path.name + LOCK_SUFFIX))

    return _unpersisted(
        path, fresh, "could not converge on an install secret file", OSError("unconverged")
    )


def _repair_unusable(path: Path, fresh: str) -> Optional[InstallSecret]:
    """Replace an unusable secret file, under a lock. ``None`` = not our turn.

    Without exclusion every concurrent starter replaces the same corrupt file
    with its own secret and each keeps the one it wrote, so they end up
    disagreeing — the very defect the link publish closes for the fresh case.
    Measured before this existed: 12 callers against a 4-byte fragment
    produced 12 different secrets.

    The lock is a file created ``O_EXCL``; one daemon wins it, re-checks under
    it (somebody may have repaired the file while this one was deciding), and
    replaces. Everyone else gets ``None`` and waits in :func:`_await_usable`.
    A lock whose holder died is stolen by the caller's second attempt, so a
    crash mid-repair costs one poll interval, not a wedged start.
    """
    lock = path.with_name(path.name + LOCK_SUFFIX)
    try:
        handle = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return None
    except OSError as exc:
        return _unpersisted(path, fresh, "could not lock the install secret for repair", exc)
    try:
        os.close(handle)
    except OSError as exc:
        del exc  # the lock exists, which is all the open was for
    try:
        existing, code, detail = _read_existing(path)
        if existing is not None:
            return InstallSecret(
                secret=existing, path=path, created=False, persisted=True, code=code, detail=detail
            )
        return _publish(path, fresh, clobber=True)
    finally:
        _unlink(lock)


def _await_usable(path: Path) -> Optional[InstallSecret]:
    """Wait :data:`REPAIR_WAIT_S` for another daemon's repair. ``None`` = it never came."""
    from embodiment.http import guard as facade  # noqa: PLC0415 - tests patch the facade's name

    deadline = time.monotonic() + facade.REPAIR_WAIT_S
    while time.monotonic() < deadline:
        existing, code, detail = _read_existing(path)
        if existing is not None:
            return InstallSecret(
                secret=existing, path=path, created=False, persisted=True, code=code, detail=detail
            )
        time.sleep(REPAIR_POLL_S)
    return None


def _publish(path: Path, fresh: str, *, clobber: bool) -> Optional[InstallSecret]:
    """Write *fresh* to a temp sibling and move it onto *path*. Never raises.

    ``clobber=False`` uses ``os.link``, which fails with ``EEXIST`` rather
    than overwriting — that is the first-start race, and ``None`` comes back
    so the caller reads whoever won. ``clobber=True`` uses ``os.replace``,
    which is atomic and is only ever called under the repair lock, so it is
    never two daemons overwriting each other.
    """
    what = (
        "could not replace the unusable install secret"
        if clobber
        else ("could not write the install secret")
    )
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        return _unpersisted(path, fresh, what, exc)
    problem = _write_secret(handle, fresh)
    if problem is not None:
        _unlink(tmp)
        return _unpersisted(path, fresh, what, problem)
    try:
        if clobber:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    except FileExistsError:
        _unlink(tmp)
        return None
    except OSError as exc:
        _unlink(tmp)
        return _unpersisted(path, fresh, what, exc)
    finally:
        if not clobber:
            _unlink(tmp)
    return InstallSecret(
        secret=fresh,
        path=path,
        created=True,
        persisted=True,
        code=SECRET_CREATED_CODE,
        detail=(
            "replaced an unusable install secret file"
            if clobber
            else "generated a new install secret on first start"
        ),
    )


def _unlink(path: Path) -> None:
    """Remove a temporary file. Never raises; a leftover is swept next start."""
    try:
        os.unlink(path)
    except OSError as exc:
        del exc  # already gone, or the directory is read-only


def _unpersisted(path: Path, fresh: str, what: str, exc: BaseException) -> InstallSecret:
    """The in-memory floor: a working secret that dies with the process."""
    return InstallSecret(
        secret=fresh,
        path=path,
        created=True,
        persisted=False,
        code=SECRET_UNPERSISTED_CODE,
        detail=f"{what}: {describe_exception(exc)}",
    )


def _write_secret(handle: int, fresh: str) -> Optional[OSError]:
    """Write and flush *fresh* to *handle*, closing it. The error, or ``None``."""
    problem: Optional[OSError] = None
    try:
        os.write(handle, fresh.encode("utf-8"))
        os.fsync(handle)
    except OSError as exc:
        problem = exc
    finally:
        try:
            os.close(handle)
        except OSError as exc:
            del exc  # a close that fails after a successful fsync changes nothing
    return problem
