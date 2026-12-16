"""Set a state file aside without ever overwriting an earlier one (review S3 of PR 133).

A file a reader read and found damaged, or of a version it does not know, is moved to
``<name>.unreadable``; when that is taken, to ``<name>.unreadable.1``, ``.2`` and so on (the
personas store's naming). The move is a hard link to the free name, which fails rather than
replace a file already there, then the removal of the original: an earlier set-aside file is
never replaced, even by a second process. Only the reader decides that a file is damaged:
a read that failed for another reason (too many open files, a passing I/O error) must not
call this.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

#: The suffix of a set-aside file.
UNREADABLE_SUFFIX = ".unreadable"
#: How many set-aside files of one name are tried before giving up.
MAX_SET_ASIDE = 1000


def set_aside(path: Path) -> Optional[Path]:
    """Move *path* to the first free ``<name>.unreadable[.n]``; the new path, or ``None``
    when nothing could be moved (the file then stays where it is)."""
    base = path.with_name(f"{path.name}{UNREADABLE_SUFFIX}")
    for number in range(MAX_SET_ASIDE):
        target = base if number == 0 else base.with_name(f"{base.name}.{number}")
        try:
            os.link(path, target)
        except FileExistsError:
            continue
        except OSError:
            return None
        try:
            path.unlink()
        except OSError:
            target.unlink(missing_ok=True)
            return None
        return target
    return None
