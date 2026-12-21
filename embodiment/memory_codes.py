"""The degradation codes of :mod:`embodiment.memory`."""

from __future__ import annotations

#: A vector cache whose model tag is not :func:`vector_model_tag` of the
#: embedder: its vectors were made in another space (another model or prompt)
#: and are never scored against this embedder's query. Semantic recall is off.
CODE_VECTOR_CACHE_MISMATCH = "vector-cache-mismatch"


#: The backfill found the embedder unreachable and stopped its tick.
CODE_BACKFILL_OFFLINE = "backfill-embedder-offline"


#: A backfill tick failed (enumeration or cache write). Recorded, never raised.
CODE_BACKFILL_FAILED = "backfill-failed"


#: A forgotten record's vector could not be dropped from the cache.
CODE_VECTOR_DROP_FAILED = "vector-drop-failed"


# --- degradation codes this layer adds to continuity's vocabulary ----------

#: Recall did not return within the caller's deadline; the turn continued
#: without memories and the worker was abandoned.
CODE_DEADLINE_EXCEEDED = "recall-deadline-exceeded"


#: A semantic recall was demoted to the lexical fast path because the embedding
#: endpoint did not answer — eidetic's own silent fallback, made visible.
CODE_EMBEDDER_OFFLINE = "embedder-offline"


#: An abandoned worker failed after its deadline had already passed. Recorded on
#: :attr:`RoomMemory.abandoned`; never raised into a later turn.
CODE_ABANDONED_RECALL = "abandoned-recall"


#: A write did not confirm within its deadline. It is still running and will
#: land; the caller simply does not get to wait for it.
CODE_REMEMBER_DEFERRED = "remember-deferred"


#: A deferred write *failed* after its deadline had passed. Recorded on
#: :attr:`RoomMemory.abandoned` — this is the record that stops a deferred write
#: from being a silently dropped one.
CODE_ABANDONED_REMEMBER = "abandoned-remember"


#: A forget (an archive-in-place) did not confirm within its deadline. Like a
#: deferred remember it is still running and will land; a later failure is
#: :data:`CODE_ABANDONED_FORGET`.
CODE_FORGET_DEFERRED = "forget-deferred"


#: A deferred forget failed after its deadline had passed. On the ledger.
CODE_ABANDONED_FORGET = "abandoned-forget"


#: A write was still in flight when :meth:`RoomMemory.close` ran out of
#: deadline. It may or may not land — the host has the record id and owns the
#: choice between waiting longer and hard-exiting.
CODE_REMEMBER_UNCONFIRMED_AT_CLOSE = "remember-unconfirmed-at-close"


#: Every in-flight slot is occupied; the call was refused rather than queued.
CODE_SATURATED = "memory-saturated"


#: The store's directory or files could not be made private. Recorded as a
#: TRANSITION, not once per write — see :meth:`RoomMemory._tighten_scope`.
CODE_PERMISSIONS = "memory-permissions"


#: A symlink was found inside the store and skipped. The tightener never
#: follows one out of its own directory; a symlink in a private store is also
#: worth a record in its own right.
CODE_STORE_SYMLINK = "memory-store-symlink-skipped"


#: The store path is itself a symlink. Nothing is read or written through it:
#: following one means operating in a directory somebody else chose.
CODE_STORE_ROOT_SYMLINK = "memory-store-root-symlink"


#: An entry at a scope-file name is not a regular file (a directory, a fifo, a
#: device). Skipped and counted, like a symlink.
CODE_STORE_NOT_REGULAR = "memory-store-not-a-file"


#: The construction sweep stopped at :data:`MAX_TIGHTEN_ENTRIES`. Files beyond
#: the cap were not tightened, and saying so is the whole point of the code.
CODE_STORE_SCAN_CAPPED = "memory-store-scan-capped"


#: The memory layer was closed; no further work is submitted.
CODE_CLOSED = "memory-closed"


#: An ingested record's text hash matched an existing record in the ingest scope.
#: The files backend would delete the older record silently; this layer reports
#: it instead (see :meth:`RoomMemory.ingest_records`).
CODE_INGEST_COLLAPSED = "memory-ingest-collapsed"


#: An ingest batch stopped early; the records it names were not written.
CODE_INGEST_NOT_ATTEMPTED = "memory-ingest-not-attempted"
