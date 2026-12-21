"""Loading or creating the install secret and the inlet credential."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Optional

from embodiment.http.guard_constants import (
    INLET_CREDENTIAL_CREATED_CODE,
    INLET_CREDENTIAL_FILENAME,
    INLET_CREDENTIAL_TIGHTENED_CODE,
    INLET_CREDENTIAL_UNPERSISTED_CODE,
    INLET_CREDENTIAL_UNREADABLE_CODE,
    INSTALL_SECRET_FILENAME,
    SECRET_CREATED_CODE,
    SECRET_TIGHTENED_CODE,
    SECRET_UNPERSISTED_CODE,
    SECRET_UNREADABLE_CODE,
)
from embodiment.http.guard_secret_write import _create, _generate, _read_existing
from embodiment.http.guard_types import InstallSecret
from embodiment.safe_reason import describe_exception


def _ensure_dir(directory: Path) -> Optional[str]:
    """Create *directory* at 0700 regardless of umask. ``None`` when usable.

    :class:`embodiment.daemon.state.DaemonState` normally owns this directory
    and has already made it 0700; this is the case where the secret is asked
    for first, and it must not be the thing that widens it.

    **A state directory that is itself a symlink is refused outright**, the
    same way :mod:`embodiment.memory` refuses a symlinked store root, and for
    a sharper reason: the secret *file* is opened ``O_NOFOLLOW``, but that
    protects nothing if the directory it is created in is a link somewhere
    else — whoever controls the link target controls the credential.
    ``mkdir(exist_ok=True)`` on an existing symlink-to-a-directory succeeds
    silently and ``os.chmod`` follows the link, so neither of those would
    have noticed; only an ``lstat`` before anything else does. Found in
    review, round 3.

    Only the final component is checked. A symlinked *parent* — an operator
    whose whole ``~/.local/state`` lives on another volume — is ordinary, and
    refusing it would refuse the machine rather than an attacker.
    """
    try:
        info: Optional[os.stat_result] = directory.lstat()
    except FileNotFoundError:
        info = None
    except OSError as exc:
        return f"could not inspect the state directory: {describe_exception(exc)}"

    if info is not None and stat.S_ISLNK(info.st_mode):
        return (
            "refusing a state directory that is a symlink: the install secret "
            "would be created behind it, where whatever controls the link "
            "target controls the credential"
        )

    try:
        if info is None:
            directory.mkdir(parents=True, exist_ok=True)
        if stat.S_IMODE(directory.lstat().st_mode) != 0o700:
            os.chmod(directory, 0o700)
    except OSError as exc:
        return f"could not prepare the state directory: {describe_exception(exc)}"
    return None


def load_or_create_install_secret(state_dir: str | Path | None) -> InstallSecret:
    """The daemon's install secret: read it, or mint one on first start.

    See :func:`_load_or_create`, which does the work for any secret file.
    """
    return _load_or_create(state_dir, INSTALL_SECRET_FILENAME)


#: The install secret's lifecycle codes and what each is called for the inlet.
_INLET_CODES = {
    SECRET_CREATED_CODE: INLET_CREDENTIAL_CREATED_CODE,
    SECRET_TIGHTENED_CODE: INLET_CREDENTIAL_TIGHTENED_CODE,
    SECRET_UNPERSISTED_CODE: INLET_CREDENTIAL_UNPERSISTED_CODE,
    SECRET_UNREADABLE_CODE: INLET_CREDENTIAL_UNREADABLE_CODE,
}


def load_or_create_inlet_credential(state_dir: str | Path | None) -> InstallSecret:
    """The event inlet's credential: its own file (:data:`INLET_CREDENTIAL_FILENAME`,
    mode 0600, in the state directory), read, or minted on first start.

    The same machinery as the install secret - ``O_NOFOLLOW`` reads, an
    owner check, tightening, an atomic ``link`` publish, an in-memory floor that
    is recorded rather than silent - on a different file, so the two secrets are
    never one string and never one file. The result's codes are the inlet's own
    (``http-inlet-credential-*``), and its detail says "inlet credential".
    Never raises.
    """
    found = _load_or_create(state_dir, INLET_CREDENTIAL_FILENAME)
    return InstallSecret(
        secret=found.secret,
        path=found.path,
        created=found.created,
        persisted=found.persisted,
        code=_INLET_CODES.get(found.code or "", found.code),
        detail=found.detail.replace("install secret", "inlet credential"),
    )


def _load_or_create(state_dir: str | Path | None, filename: str) -> InstallSecret:
    """A secret file in *state_dir*: read it, or mint one on first start.

    Never raises. Every departure from silence is a code the caller records:
    a fresh secret (:data:`SECRET_CREATED_CODE`), a file that had to be
    tightened (:data:`SECRET_TIGHTENED_CODE`), a file that could not be read
    and was NOT overwritten (:data:`SECRET_UNREADABLE_CODE`), or a secret that
    exists only in memory because nothing could be written
    (:data:`SECRET_UNPERSISTED_CODE` — every client must re-read it after a
    restart, which is exactly the kind of "looks healthy, is not" state C3
    exists to make visible).

    The file is created with ``O_EXCL`` at mode 0600, so two daemons racing
    the first start converge on one secret rather than clobbering each other.
    """
    if state_dir is None:
        return InstallSecret(
            secret=_generate(),
            path=None,
            created=True,
            persisted=False,
            code=SECRET_UNPERSISTED_CODE,
            detail="no state directory was given; the install secret lives in memory only",
        )

    directory = Path(state_dir)
    path = directory / filename
    problem = _ensure_dir(directory)
    if problem is not None:
        return InstallSecret(
            secret=_generate(),
            path=None,
            created=True,
            persisted=False,
            code=SECRET_UNPERSISTED_CODE,
            detail=problem,
        )

    existing, code, detail = _read_existing(path)
    if existing is not None:
        return InstallSecret(
            secret=existing, path=path, created=False, persisted=True, code=code, detail=detail
        )
    if code == SECRET_UNREADABLE_CODE:
        return InstallSecret(
            secret=_generate(), path=path, created=True, persisted=False, code=code, detail=detail
        )

    return _create(path)
