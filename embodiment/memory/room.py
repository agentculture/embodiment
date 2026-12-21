"""The :class:`RoomMemory` class of :mod:`embodiment.memory`."""

from __future__ import annotations

import os
import threading
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from embodiment import continuity
from embodiment.continuity import Degradation
from embodiment.memory.common import DEFAULT_MAX_WORKERS, MAX_ABANDONED, MAX_INFLIGHT, _StrPath
from embodiment.memory.forget import _RoomForget
from embodiment.memory.helpers import (
    _elapsed,
    _enumerate_scope,
    _reinforce_records,
    _spawn_daemon_thread,
    default_embed_probe,
)
from embodiment.memory.jobs import _RoomJobs
from embodiment.memory.lifecycle import _RoomLifecycle
from embodiment.memory.listing import _RoomListing
from embodiment.memory.recall import _RoomRecall
from embodiment.memory.semantic import _RoomSemantic
from embodiment.memory.store import _RoomStore
from embodiment.memory.tallies import MemorySeams, SemanticRecall
from embodiment.memory.write import _RoomWrite


class RoomMemory(
    _RoomStore,
    _RoomJobs,
    _RoomWrite,
    _RoomForget,
    _RoomListing,
    _RoomRecall,
    _RoomSemantic,
    _RoomLifecycle,
):
    """Private, pinned, deadline-bounded memory for a daemon that hears a room.

    Every seam is injectable — *recall_fn* and *remember_fn* (via
    :class:`MemorySeams`), *embed_probe* (via :class:`SemanticRecall`) and
    *executor* — because the properties that matter here are only testable that
    way: a deadline test needs a backend that blocks on command rather than one
    that really sleeps, and a mode test needs an embedder that is down without
    taking the machine's network down with it.
    """

    def __init__(
        self,
        data_dir: _StrPath,
        *,
        scope: str = continuity.DEFAULT_SCOPE,
        added_by: Optional[str] = None,
        backend: str = continuity.DEFAULT_BACKEND,
        executor: Optional[ThreadPoolExecutor] = None,
        ingest_scope: Optional[str] = None,
        max_abandoned: int = MAX_ABANDONED,
        max_workers: int = DEFAULT_MAX_WORKERS,
        max_inflight: int = MAX_INFLIGHT,
        seams: Optional[MemorySeams] = None,
        semantic: Optional[SemanticRecall] = None,
    ) -> None:
        seams = seams or MemorySeams()
        semantic = semantic or SemanticRecall()
        #: Pinned ONCE, here. Made ABSOLUTE so nothing about it depends on the
        #: host's cwd at the moment of a later call — but deliberately NOT
        #: ``resolve()``\ d. ``resolve()`` follows symlinks, so a store path
        #: that was a link to somebody else's directory used to be replaced by
        #: its target: the pin then named the attacker's path and every
        #: subsequent check was performed there. A pin that follows a link is
        #: not a pin. The literal path is kept and the link is refused at open
        #: time instead (:meth:`_open_store`).
        self._data_dir = Path(os.path.abspath(Path(str(data_dir)).expanduser()))
        self._scope = scope
        self._added_by = added_by
        self._backend = backend
        self._remember_fn = seams.remember_fn or continuity.remember
        self._recall_fn = seams.recall_fn or continuity.recall
        self._archive_fn = seams.archive_fn or continuity.archive
        self._list_fn = seams.list_fn or _enumerate_scope
        #: When set, :meth:`recall` also reads this one scope (private), inside
        #: the same deadline, and no other. Opt-in so a room that never ingests
        #: reads exactly what it always read.
        self._ingest_scope = ingest_scope
        self._embed_probe = semantic.embed_probe or default_embed_probe
        #: Semantic recall (t12). *embedder* is an ``embodiment.vectors.
        #: EmbedderClient`` (or a fake with ``embed``/``state``/``maybe_reprobe``
        #: and ``model``); *vector_cache* must be :func:`vector_cache_for` of it.
        self._embedder = semantic.embedder
        self._vector_cache = semantic.vector_cache
        self._threshold = float(semantic.similarity_threshold)
        self._reinforce_fn = seams.reinforce_fn or _reinforce_records
        self._clock = seams.clock or _elapsed
        self._spawn = seams.spawn or _spawn_daemon_thread
        self._semantic = {
            "recalls": 0,
            "query_embeds": 0,
            "cached_hits": 0,
            "uncached_skipped": 0,
            "below_threshold": 0,
            "returned": 0,
            "demotions": 0,
        }
        self._last_relevance: Optional[float] = None
        self._backfill = {
            "ticks": 0,
            "embedded": 0,
            "failed": 0,
            "remaining": None,
            "offline_ticks": 0,
            "write_wakes": 0,
        }
        self._backfill_offline = False
        self._backfill_running = False
        self._backfill_stop = threading.Event()
        # Set by a write that changed a record's text; the loop clears it BEFORE
        # each tick, so a write landing mid-tick leaves it set (no lost wake-up).
        self._backfill_wake = threading.Event()
        self._backfill_done = threading.Event()
        self._backfill_done.set()
        self._vectors_dropped = 0

        # Threads absorb hung calls; they do not prevent them. A hung eidetic
        # call holds a process-global lock, so extra workers buy the *next* call
        # the chance to start and fail fast on its own deadline rather than
        # queueing invisibly. The real bound is `max_inflight` below.
        self._executor = executor or ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)), thread_name_prefix="embodiment-memory"
        )
        self._owns_executor = executor is None
        self._max_inflight = max(1, int(max_inflight))
        self._inflight = 0
        # In-flight work, split by kind because close treats them differently: a
        # write is waited for and named, a read is dropped. Writes map to their
        # record ID — never their text.
        self._writes: dict["Future[Any]", str] = {}
        self._reads: set["Future[Any]"] = set()
        #: The ingest enumeration in flight, shared by every list_ingest caller
        #: until it finishes (review of PR #98, 2026-10-24).
        self._ingest_listing: Optional["Future[Any]"] = None
        self._closed = False
        # Reentrant: several append sites already hold this lock when they
        # record a degradation, and _record_abandoned takes it too.
        self._lock = threading.RLock()
        self._last_mode: Optional[str] = None
        self._abandoned: deque[Degradation] = deque(maxlen=max(1, int(max_abandoned)))
        self._abandoned_dropped = 0
        # Permission tightening state. ``_permissions_ok`` makes a failure a
        # recorded TRANSITION (C3) rather than one record per write, which
        # would evict every other degradation from the bounded ledger during
        # exactly the outage that made it fail.
        self._permissions_ok = True
        self._permission_failures = 0
        self._symlinks_skipped = 0
        self._non_files_skipped = 0
        self._root_is_symlink = False
        self._recorded_once: set[str] = set()

        # Last, because it records degradations and therefore needs the ledger.
        self._ensure_private_store()
        self._check_vector_cache()

    def __enter__(self) -> "RoomMemory":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()
