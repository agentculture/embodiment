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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from embodiment.set_aside import set_aside

ARRIVALS_NAME = "arrivals.json"
#: Format version of the file. A file of another version is left unread (moved aside),
#: so a roll back to a previous release never misreads it (spec: the rollout steps).
#: ``entered`` (D5 t17: the arrival entered a completion) was added within version 1: it
#: is additive, a record without it reads as not entered, and a reader that does not know
#: it keeps it, so no version change was needed.
#: Version 2 keys a relayed event apart from the run reader's arrivals (:func:`relay_key`):
#: in version 1 both shared one key space, so a relay could take a run's arrival id. A
#: version 1 file is migrated when it is read (its relayed arrivals move to their relay
#: key) and written as version 2 with the next save; a release before 2 sets a version 2
#: file aside, as the rule above says.
FORMAT_VERSION = 2
_MIGRATED_VERSION = 1

QUIET, NORMAL, URGENT = "quiet", "normal", "urgent"
LEVELS = (QUIET, NORMAL, URGENT)

#: Where an arrival came from: an event a workflow relayed, or a run Gwen started.
ORIGIN_RELAY, ORIGIN_RUN = "relay", "run"
ORIGINS = (ORIGIN_RELAY, ORIGIN_RUN)
#: The source the run reader stores its arrivals under; the inlet refuses it from a relay.
RUN_SOURCE = "run"
#: A relayed event's key in the store is its id behind this prefix. The run reader's keys
#: begin ``run:`` and may never begin with this prefix, so no relayed id, whatever it holds,
#: can equal an arrival of a run Gwen started.
RELAY_KEY_PREFIX = "relay:"


def relay_key(event_id: str) -> str:
    """The store's key (and the arrival's id) of the relayed event *event_id*."""
    return f"{RELAY_KEY_PREFIX}{event_id}"


#: An event older than this is dropped and counted (publishing a store with history replays
#: it from its first event, c-claim on the flood). The number is a choice of this module,
#: not measured: a day is longer than any live event is worth showing and shorter than
#: MAX_ARRIVAL_AGE_S, so an id seen once is still remembered when the same event returns.
MAX_EVENT_AGE_S = 24 * 3600.0
#: Stored arrivals older than this (since they were received) are pruned. A choice, not a
#: measurement: a month, the same span as the core's retention of run directories.
MAX_ARRIVAL_AGE_S = 30 * 24 * 3600.0
#: Cap on arrivals kept. Past it, arrivals are pruned whatever their age, in this order:
#: seen before unseen, relayed before a run's, then oldest first; an arrival of a run that
#: has not finished is never pruned (review of t18, finding 5), so the cap can be passed
#: while unfinished runs hold more than it.
MAX_KEPT_ARRIVALS = 500
#: Cap on the ids of pruned relayed events kept (id and received time only) so that a
#: pruned id is still a duplicate for :data:`MAX_EVENT_AGE_S`. A choice, not a measurement:
#: a day of the inlet's whole cap (60 in 10 minutes) is 8640, rounded up.
MAX_KEPT_RELAY_IDS = 10_000
#: Cap on a stored text, so the file stays bounded whatever a workflow sends. The event
#: inlet's longest accepted text is this same number (``http.server.INLET_TEXT_MAX_CHARS``
#: reads it): a text the route accepts is kept whole, never cut without a word. It was 2000
#: while the inlet accepted 4000 (D5 t18); the number is the agent's, the spec gives none.
MAX_TEXT_CHARS = 4000
#: Cap on the length of an id, a source or a conversation id.
MAX_FIELD_CHARS = 200
#: The core removes a run's directory after this long; the run book uses it (c81) and a
#: run past it is shown as gone, never as failed.
RUN_RETENTION_S = 30 * 24 * 3600.0


def past_retention(run_started_at: float, now: float) -> bool:
    """True when the core has removed (or is about to remove) the run's directory, so the
    run is shown as gone, never as failed."""
    return now - run_started_at > RUN_RETENTION_S


#: Results of :meth:`ArrivalStore.add`.
STORED, DUPLICATE = "stored", "duplicate"
DROPPED_OLD, DROPPED_RUN_KNOWN = "dropped-old", "dropped-run-known"
INVALID, SAVE_FAILED = "invalid", "save-failed"

#: The note that an arrival entered a completion (D5 t17), kept apart from ``seen``.
ENTERED = "entered"

_COUNTERS = ("dropped_old", "dropped_run_known", "duplicates", "pruned")


@dataclass(frozen=True)
class AddResult:
    status: str
    arrival: Optional[dict[str, Any]] = None

    @property
    def ok(self) -> bool:
        """True when the arrival is on disk (new, or already there)."""
        return self.status in (STORED, DUPLICATE)


def _sync_dir(directory: Path) -> None:
    """Make the rename itself durable: fsync the directory. A platform that refuses to
    open or sync a directory is ignored (the file was still synced before the rename)."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # the platform refuses fsync on a directory; the rename stands without it
    finally:
        os.close(fd)


class _NotRead(dict):  # type: ignore[type-arg]
    """The arrivals of a read that failed for a passing reason: empty, never cached and
    never saved (:meth:`ArrivalStore._save` refuses it)."""


def _never_known(_run_id: str) -> bool:
    return False


def _always_active(_run_id: str) -> bool:
    """Without a run book every run counts as unfinished: its arrivals are never pruned."""
    return True


def _text(value: Any, limit: int) -> Optional[str]:
    return value[:limit] if isinstance(value, str) else None


def _rekeyed(stored: dict[Any, Any]) -> dict[Any, Any]:
    """A version 1 file's arrivals with each relayed one moved to its relay key."""
    return {
        (
            relay_key(k)
            if isinstance(k, str) and isinstance(v, dict) and v.get("origin") == ORIGIN_RELAY
            else k
        ): v
        for k, v in stored.items()
    }


def _relay_ids(value: Any) -> dict[str, float]:
    """The file's remembered relayed ids, the valid ones only."""
    if not isinstance(value, dict):
        return {}
    return {
        k: float(v)
        for k, v in value.items()
        if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def _prune_order(arrival: dict[str, Any], key: str) -> tuple[bool, bool, float, str]:
    """Seen first, then relayed before a run's, then the oldest."""
    return (not arrival["seen"], arrival["origin"] != ORIGIN_RELAY, arrival["received_at"], key)


def _text_and_time(text: Any, at: Any) -> bool:
    """*text* is a string and *at* a number (never a bool)."""
    return isinstance(text, str) and not isinstance(at, bool) and isinstance(at, (int, float))


def _ids_fit(fields: tuple[Any, ...], ids: tuple[Any, ...]) -> bool:
    """Every field is a string or absent, the first two (the event's id and its source) are
    not empty, and no id is longer than :data:`MAX_FIELD_CHARS`."""
    if not fields[0] or not fields[1]:
        return False
    if any(f is not None and not isinstance(f, str) for f in fields):
        return False
    return all(len(f) <= MAX_FIELD_CHARS for f in ids if f)


def _key(event_id: str, origin: str) -> Optional[str]:
    """The store's key of an event; ``None`` for a run reader's id in the relay key space."""
    if origin == ORIGIN_RELAY:
        return relay_key(event_id)
    return None if event_id.startswith(RELAY_KEY_PREFIX) else event_id


class ArrivalStore:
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

    # -- bounds ------------------------------------------------------------------------
    def _protected(self, arrival: dict[str, Any]) -> bool:
        """An arrival of a run Gwen started that has not finished: never pruned."""
        run_id = arrival.get("run_id")
        return arrival["origin"] == ORIGIN_RUN and bool(run_id) and self._run_active(run_id)

    def _prune(self, arrivals: dict[str, dict[str, Any]], now: float) -> int:
        """Drop the arrivals past the age bound, then past the count cap in the order
        :data:`MAX_KEPT_ARRIVALS` states; an unfinished run's are kept. The ids of the
        relayed ones still inside the event age are remembered."""
        self._forget_relay_ids(now)
        prunable = [k for k, a in arrivals.items() if not self._protected(a)]
        old = [k for k in prunable if now - arrivals[k]["received_at"] > self._max_arrival_age_s]
        extra = len(arrivals) - len(old) - self._max_kept
        if extra > 0:
            gone = set(old)
            rest = [k for k in prunable if k not in gone]
            rest.sort(key=lambda k: _prune_order(arrivals[k], k))
            old.extend(rest[:extra])
        for key in old:
            self._remember_relayed(arrivals.pop(key), now)
        self._counters["pruned"] += len(old)
        return len(old)

    def _remember_relayed(self, arrival: dict[str, Any], now: float) -> None:
        key, received = arrival["arrival_id"], arrival["received_at"]
        if arrival["origin"] != ORIGIN_RELAY or now - received > self._max_event_age_s:
            return
        self._relay_ids[key[len(RELAY_KEY_PREFIX) :]] = received
        while len(self._relay_ids) > self._max_relay_ids:
            del self._relay_ids[min(self._relay_ids, key=self._relay_ids.__getitem__)]

    def _forget_relay_ids(self, now: float) -> None:
        old = [
            e for e, received in self._relay_ids.items() if now - received > self._max_event_age_s
        ]
        for event_id in old:
            del self._relay_ids[event_id]

    def _relay_remembered(self, event_id: str, now: float) -> bool:
        received = self._relay_ids.get(event_id)
        return received is not None and now - received <= self._max_event_age_s

    def prune(self) -> int:
        """Apply the bounds now; the number of arrivals removed."""
        with self._lock:
            arrivals = self._load()
            removed = self._prune(arrivals, self._clock())
            if removed:
                self._save(arrivals)
            return removed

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

    def mark_seen(self, arrival_ids: Iterable[str]) -> int:
        """Mark arrivals seen; how many changed. Unknown ids are ignored."""
        with self._lock:
            arrivals = self._load()
            changed = 0
            for key in arrival_ids:
                rec = arrivals.get(key)
                if rec is not None and not rec["seen"]:
                    rec["seen"] = True
                    changed += 1
            if changed:
                self._save(arrivals)
            return changed

    def mark_entered(self, arrival_ids: Iterable[str]) -> int:
        """Note that arrivals entered a completion (D5 t17): Gwen has read them, so they
        are not fed to a turn again. Separate from ``seen``, which only the operator sets.
        How many changed; unknown ids are ignored."""
        with self._lock:
            arrivals = self._load()
            changed = 0
            for key in arrival_ids:
                rec = arrivals.get(key)
                if rec is not None and not rec[ENTERED]:
                    rec[ENTERED] = True
                    changed += 1
            if changed:
                self._save(arrivals)
            return changed

    def mark_run_gone(self, run_id: str) -> int:
        """The core no longer has this run: its arrivals are shown as gone (not failed)."""
        with self._lock:
            arrivals = self._load()
            hit = [a for a in arrivals.values() if a["run_id"] == run_id and not a["gone"]]
            for rec in hit:
                rec["gone"] = True
            if hit:
                self._save(arrivals)
            return len(hit)

    # -- reading -----------------------------------------------------------------------
    def get(self, arrival_id: str) -> Optional[dict[str, Any]]:
        """The arrival under its id: a run reader's as it gave it, a relayed event's as
        :func:`relay_key` of the relay's id."""
        with self._lock:
            rec = self._load().get(arrival_id)
            return dict(rec) if rec else None

    def has_relayed(self, event_id: str) -> bool:
        """Whether the relayed event *event_id* is known: a repeat of it is a duplicate."""
        with self._lock:
            arrivals = self._load()
            return relay_key(event_id) in arrivals or self._relay_remembered(
                event_id, self._clock()
            )

    def list(
        self, since: Optional[float] = None, unseen_only: bool = False
    ) -> list[dict[str, Any]]:
        """Arrivals oldest first by received time; ``since`` keeps those received after it
        (what a page that reconnects needs)."""
        with self._lock:
            now = self._clock()
            arrivals = self._load()
            if self._prune(arrivals, now):
                self._save(arrivals)
            found = [
                a
                for a in arrivals.values()
                if (since is None or a["received_at"] > since) and not (unseen_only and a["seen"])
            ]
            found.sort(key=lambda a: (a["received_at"], a["arrival_id"]))
            return [dict(a) for a in found]

    def unseen_count(self) -> int:
        return len(self.list(unseen_only=True))

    def status(self) -> dict[str, Any]:
        """Counts for the status page: kept, unseen, and the drops since the file began."""
        with self._lock:
            arrivals = self._load()
            return {
                "available": not isinstance(arrivals, _NotRead),
                "kept": len(arrivals),
                "unseen": sum(1 for a in arrivals.values() if not a["seen"]),
                **self._counters,
                "save_failures": self.save_failures,
                "unreadable": self.unreadable,
                "read_failures": self.read_failures,
            }
