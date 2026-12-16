"""The one default conversation for relayed events, kept across a restart (owner, 2026-12-15).

"1 default conversation by default, but side conversations allowed. Default conversation can
change (Move to another one or create a new one)". This module is only the remembered id: one
small 0600 JSON file in the state directory, ``arrivals-default.json``, format
:data:`FORMAT_VERSION`, written atomically in the pattern of the run book (through
:mod:`embodiment.push._files`, which follows it). A file of another version, or one that cannot
be read or has the wrong shape, is moved aside to ``arrivals-default.json.unreadable``, never
read or overwritten in place, and means "no default yet"; it is counted in :attr:`unreadable`.

What may set the default, and when, is :class:`embodiment.arrivals.inlet.EventInlet`'s: the
inlet holds its own lock around "read the default, create, set". Nothing here raises.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.push._files import read_versioned, set_aside, write_versioned

DEFAULT_NAME = "arrivals-default.json"
#: Format version of the file. A file with another version is set aside, never read.
FORMAT_VERSION = 1
#: The file's one key: ``{"version": 1, "default": {"conversation_id", "how", "at"}}``.
_KEY = "default"
_CONVERSATION = "conversation_id"

#: How the default was last set: an event created it (none existed and the daemon had no live
#: conversation), the operator moved it to a conversation Gwen has, the operator opened a new
#: one for events, or an event joined the live conversation (none existed; owner decision,
#: 2026-12-16: the default starts as the conversation the operator is in).
SET_BY_EVENT, SET_BY_MOVE, SET_BY_OPERATOR, SET_BY_LIVE = "event", "moved", "operator", "live"
_HOWS = (SET_BY_EVENT, SET_BY_MOVE, SET_BY_OPERATOR, SET_BY_LIVE)

#: A conversation id as the inlet accepts one (the route's token rule).
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,160}\Z")


def valid_id(value: Any) -> bool:
    """A conversation id of the inlet's token shape."""
    return isinstance(value, str) and bool(_ID.match(value))


def _valid(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    conversation = record.get(_CONVERSATION)
    return conversation is None or valid_id(conversation)


class DefaultConversation:
    """The default conversation's id, on disk when *path* is given (else in memory only)."""

    def __init__(self, path: Optional[Path], clock: Callable[[], float] = time.time) -> None:
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self._lock = threading.Lock()
        self._loaded = False
        self._id: Optional[str] = None
        self.unreadable = 0
        self.save_failures = 0

    def _load(self) -> None:
        """Read the file once. Caller holds ``self._lock``."""
        if self._loaded:
            return
        self._loaded = True
        if self._path is None:
            return
        record, moved = read_versioned(self._path, FORMAT_VERSION, _KEY)
        if moved:
            self.unreadable += 1
            return
        if record is None:
            return
        if not _valid(record):
            self.unreadable += 1
            set_aside(self._path)
            return
        self._id = record.get(_CONVERSATION)

    def get(self) -> Optional[str]:
        """The default conversation's id, or ``None`` when there is none yet."""
        with self._lock:
            self._load()
            return self._id

    def set(self, conversation_id: str, how: str) -> bool:
        """Make *conversation_id* the default and save it. On a failed save nothing changes
        and the answer is False (the caller decides whether to :meth:`hold` it anyway)."""
        if not valid_id(conversation_id) or how not in _HOWS:
            return False
        with self._lock:
            self._load()
            if self._path is not None:
                record = {_CONVERSATION: conversation_id, "how": how, "at": self._clock()}
                if not write_versioned(self._path, FORMAT_VERSION, _KEY, record):
                    self.save_failures += 1
                    return False
            self._id = conversation_id
            return True

    def hold(self, conversation_id: str) -> None:
        """Make it the default in memory only (a save failed): events keep sharing it until
        the daemon restarts."""
        with self._lock:
            self._load()
            self._id = conversation_id
