"""Atomic, versioned, 0600 JSON files for the push module (the pattern of the run book)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

from embodiment.set_aside import set_aside as set_aside_file

FILE_MODE = 0o600


def _sync_dir(directory: Path) -> None:
    """Make the rename durable. A platform that refuses to sync a directory is ignored."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # the rename stands without it; the file itself was synced before
    finally:
        os.close(fd)


def write_versioned(path: Path, version: int, key: str, payload: Any) -> bool:
    """Write ``{"version": version, key: payload}`` atomically with mode 0600. False on failure."""
    body = {"version": version, key: payload}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".push-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(body, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, FILE_MODE)
            os.replace(tmp, path)
            _sync_dir(path.parent)
        except OSError:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError:
        return False
    return True


class FileUnavailable(OSError):
    """A read that failed for a passing reason (too many open files, an I/O error): the file
    was not read, so nothing is known to be wrong with it and nothing was moved (review S3 of
    PR 133). The caller must not write over it on the strength of this read."""


def set_aside(path: Path) -> None:
    """Move a file this module read and cannot use out of the way, to a free
    ``<name>.unreadable[.n]``: never over an earlier one (:func:`embodiment.set_aside`)."""
    set_aside_file(path)  # when nothing could be moved, the next save replaces it


def read_versioned(path: Path, version: int, key: str) -> tuple[Optional[Any], bool]:
    """Read what :func:`write_versioned` wrote.

    Returns ``(payload, moved_aside)``. A missing file is ``(None, False)``. A file that was
    read and is damaged, not an object, of another version or without ``key`` is moved
    aside and returns ``(None, True)``. Any other read error raises :class:`FileUnavailable`
    and moves nothing.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return None, False
    except ValueError:
        set_aside(path)
        return None, True
    except OSError as exc:
        raise FileUnavailable(exc.errno, "the file could not be read now") from exc
    if not isinstance(data, dict) or data.get("version") != version or key not in data:
        set_aside(path)
        return None, True
    return data[key], False
