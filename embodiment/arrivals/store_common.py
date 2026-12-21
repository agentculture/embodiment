"""The arrival store's constants, result type and file helpers (moved from
:mod:`embodiment.arrivals.store`, which re-exports them)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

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
