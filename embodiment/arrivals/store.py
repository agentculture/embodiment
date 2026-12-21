"""The durable record under arrivals (D5, claims c81 and h64).

An arrival is something that reaches Gwen without the operator having just spoken: an event
relayed by a workflow through the inlet, or a change in a run Gwen started (a question, an
end, a failure). It is shown in her chat, heard at a gap and may cause a push; this module
is only the record. Pure state plus one 0600 JSON file with a format version (the pattern
of :mod:`embodiment.mesh_asks`): no daemon, no network. The run book is not imported; the
caller injects ``run_known``, a function that says whether a run id is in it.

Nothing here raises: failures come back as values (:class:`AddResult`).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.arrivals.store_common import (  # noqa: F401  # re-exported: the moved names
    _COUNTERS,
    _MIGRATED_VERSION,
    ARRIVALS_NAME,
    DROPPED_OLD,
    DROPPED_RUN_KNOWN,
    DUPLICATE,
    ENTERED,
    FORMAT_VERSION,
    INVALID,
    LEVELS,
    MAX_ARRIVAL_AGE_S,
    MAX_EVENT_AGE_S,
    MAX_FIELD_CHARS,
    MAX_KEPT_ARRIVALS,
    MAX_KEPT_RELAY_IDS,
    MAX_TEXT_CHARS,
    NORMAL,
    ORIGIN_RELAY,
    ORIGIN_RUN,
    ORIGINS,
    QUIET,
    RELAY_KEY_PREFIX,
    RUN_RETENTION_S,
    RUN_SOURCE,
    SAVE_FAILED,
    STORED,
    URGENT,
    AddResult,
    _always_active,
    _ids_fit,
    _key,
    _never_known,
    _NotRead,
    _prune_order,
    _rekeyed,
    _relay_ids,
    _sync_dir,
    _text,
    _text_and_time,
    past_retention,
    relay_key,
)
from embodiment.arrivals.store_prune import (  # noqa: F401  # re-exported: the moved names
    _StorePrune,
)
from embodiment.arrivals.store_read import (  # noqa: F401  # re-exported: the moved names
    _StoreRead,
)
from embodiment.set_aside import set_aside


class ArrivalStore(_StorePrune, _StoreRead):
    """Arrivals kept across restarts. Never raises."""

    def __init__(
        self,
        path: Any,
        clock: Callable[[], float] = time.time,
        run_known: Callable[[str], bool] = _never_known,
        max_event_age_s: float = MAX_EVENT_AGE_S,
        max_arrival_age_s: float = MAX_ARRIVAL_AGE_S,
        max_kept: int = MAX_KEPT_ARRIVALS,
        run_active: Callable[[str], bool] = _always_active,
        max_relay_ids: int = MAX_KEPT_RELAY_IDS,
    ) -> None:
        self._path = Path(path)
        self._clock = clock
        self._run_known = run_known
        self._max_event_age_s = max_event_age_s
        self._max_arrival_age_s = max_arrival_age_s
        self._max_kept = max_kept
        #: Whether a run Gwen started has not finished: its arrivals are never pruned.
        self._run_active = run_active
        self._max_relay_ids = max_relay_ids
        #: Pruned relayed events' ids -> when they were received (a repeat is a duplicate).
        self._relay_ids: dict[str, float] = {}
        self._lock = threading.Lock()
        self._arrivals: Optional[dict[str, dict[str, Any]]] = None
        self._counters: dict[str, int] = dict.fromkeys(_COUNTERS, 0)
        self.save_failures = 0
        self.unreadable = 0
        #: Reads that failed for a passing reason: nothing was moved (review S3 of PR 133).
        self.read_failures = 0

    # -- persistence -------------------------------------------------------------------
    @staticmethod
    def _valid(key: Any, rec: Any) -> bool:
        return (
            isinstance(key, str)
            and isinstance(rec, dict)
            and rec.get("level") in LEVELS
            and rec.get("origin") in ORIGINS
            and all(isinstance(rec.get(k), str) for k in ("source", "text"))
            and all(isinstance(rec.get(k), (int, float)) for k in ("at", "received_at"))
            and isinstance(rec.get("seen"), bool)
            and isinstance(rec.get("gone"), bool)
        )

    def _set_aside(self) -> None:
        """A file read and found damaged or of another version: moved to a free
        ``<name>.unreadable[.n]``, never over an earlier one (review S3 of PR 133)."""
        self.unreadable += 1
        if set_aside(self._path) is None:
            self.save_failures += 1

    def _read_file(self) -> Optional[dict[str, Any]]:
        """The file's content: ``{}`` when there is none, or when it was damaged or of
        another version (set aside); ``None`` when the read failed for a passing reason
        (counted, nothing moved)."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return {}
        except ValueError:
            self._set_aside()
            return {}
        except OSError:
            self.read_failures += 1
            return None
        if data is None:
            return {}  # a file that says null holds nothing, as before
        versions = (FORMAT_VERSION, _MIGRATED_VERSION)
        if not isinstance(data, dict) or data.get("version") not in versions:
            self._set_aside()
            return {}
        return data

    def _load(self) -> dict[str, dict[str, Any]]:
        """The arrivals, read once. A read that failed for a reason other than "not found"
        (too many open files, a passing I/O error) is unavailable for this call only: it
        returns an empty :class:`_NotRead`, which no save writes over the file, moves
        nothing and is counted in ``read_failures`` (review S3 of PR 133)."""
        if self._arrivals is not None:
            return self._arrivals
        data = self._read_file()
        if data is None:
            return _NotRead()
        stored = data.get("arrivals")
        stored = stored if isinstance(stored, dict) else {}
        if data.get("version") == _MIGRATED_VERSION:
            stored = _rekeyed(stored)
        self._arrivals = {
            k: {**v, "arrival_id": k, ENTERED: v.get(ENTERED) is True}
            for k, v in stored.items()
            if self._valid(k, v)
        }
        self._relay_ids = _relay_ids(data.get("relay_ids"))
        counters = data.get("counters")
        for name in _COUNTERS:
            value = counters.get(name) if isinstance(counters, dict) else None
            self._counters[name] = value if isinstance(value, int) and value >= 0 else 0
        return self._arrivals

    def _save(self, arrivals: dict[str, dict[str, Any]]) -> bool:
        if isinstance(arrivals, _NotRead):
            return False  # the file was not read: writing would replace what it holds
        body = {
            "version": FORMAT_VERSION,
            "counters": dict(self._counters),
            "relay_ids": dict(self._relay_ids),
            "arrivals": {
                k: {f: v for f, v in a.items() if f != "arrival_id"} for k, a in arrivals.items()
            },
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".arrivals-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(body, fh)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, self._path)
                _sync_dir(self._path.parent)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            self.save_failures += 1
            return False
        return True

    # -- writing -----------------------------------------------------------------------
    def add(
        self,
        event_id: str,
        level: str,
        source: str,
        text: str,
        at: float,
        origin: str = ORIGIN_RELAY,
        conversation_id: Optional[str] = None,
        run_id: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> AddResult:
        """Record an arrival; it is on disk when this returns :data:`STORED`.

        A relayed event (``origin`` relay) is kept under :func:`relay_key` of its id, the
        run reader's under its id as given (which may not begin :data:`RELAY_KEY_PREFIX`):
        the two never meet. ``at`` is the event's own time. A relayed event older than
        the age bound, or about a run in the run book, is dropped and counted; an arrival
        from the run reader itself (``origin`` run) is never dropped for its age or its run
        id. A repeated ``event_id`` is a :data:`DUPLICATE`, and a dropped event
        (:data:`DROPPED_OLD`, :data:`DROPPED_RUN_KNOWN`) changes nothing but its count,
        which is kept in memory only and reaches disk with the next save made for another
        reason: a relay that retries, or a replayed history, must not rewrite the file each
        time, and these counters can lose their last increments in a crash. One whose
        prune removed arrivals does save, so what a crash can lose is only the count; one
        that prunes nothing writes nothing. An ``event_id``, ``run_id`` or
        ``conversation_id`` longer than :data:`MAX_FIELD_CHARS` is :data:`INVALID`
        (truncating would let two different ids collide); only free text (``text``,
        ``source``, ``kind``) is capped."""
        fields = (event_id, source, conversation_id, run_id, kind)
        if (
            level not in LEVELS
            or origin not in ORIGINS
            or not _text_and_time(text, at)
            or not _ids_fit(fields, (event_id, run_id, conversation_id))
        ):
            return AddResult(INVALID)
        key = _key(event_id, origin)
        if key is None:
            return AddResult(INVALID)
        with self._lock:
            now = self._clock()
            arrivals = self._load()
            pruned = self._prune(arrivals, now)
            if key in arrivals or (
                origin == ORIGIN_RELAY and self._relay_remembered(event_id, now)
            ):
                self._counters["duplicates"] += 1  # memory only: see the docstring
                if pruned:
                    self._save(arrivals)  # the prune is a change to the file, so it is kept
                known = arrivals.get(key)
                return AddResult(DUPLICATE, dict(known) if known else None)
            # The age drop is for relayed events (a replayed history); an arrival from
            # Gwen's own run reader is never dropped for age, only pruned later by the
            # arrivals' own bound.
            # A dropped event writes nothing: its count is kept in memory and reaches disk
            # with the next save (as a duplicate's does), so a replayed history does not
            # rewrite the whole file once per event (review of t18, finding 4).
            if origin == ORIGIN_RELAY and now - at > self._max_event_age_s:
                return self._dropped(arrivals, pruned, "dropped_old", DROPPED_OLD)
            if origin == ORIGIN_RELAY and run_id and self._run_known(run_id):
                return self._dropped(arrivals, pruned, "dropped_run_known", DROPPED_RUN_KNOWN)
            rec = {
                "arrival_id": key,
                "level": level,
                "origin": origin,
                "source": source[:MAX_FIELD_CHARS],
                "conversation_id": conversation_id,
                "run_id": run_id,
                "kind": _text(kind, MAX_FIELD_CHARS),
                "text": text[:MAX_TEXT_CHARS],
                "at": float(at),
                "received_at": now,
                "seen": False,
                "gone": False,
                ENTERED: False,
            }
            arrivals[key] = rec
            if not self._save(arrivals):
                del arrivals[key]
                return AddResult(SAVE_FAILED)
            return AddResult(STORED, dict(rec))

    def _dropped(
        self, arrivals: dict[str, dict[str, Any]], pruned: int, counter: str, status: str
    ) -> AddResult:
        """Count a dropped event in memory; save only when the prune changed the file."""
        self._counters[counter] += 1
        if pruned:
            self._save(arrivals)
        return AddResult(status)
