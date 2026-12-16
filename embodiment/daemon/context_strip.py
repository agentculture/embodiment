"""The points of the context strip (D5 task t20): vectors for the page, no text.

The still strip on Gwen's page draws one dot per chunk of the context the live
conversation's completion is given. This module owns the daemon's side: it asks
:class:`embodiment.context_chunks.ContextChunker` (the stated rule is there) to cut
the context and serves the result as ``GET /api/context/points``.

The turn never waits for it, by construction:

* The route answers from a stored snapshot. It never chunks or embeds on the thread
  that asked.
* A change of the context starts ONE refresh on a thread of its own (a daemon thread,
  at most one at a time, and not before :data:`MIN_REFRESH_INTERVAL_S` has passed since
  the last one started). The refresh takes no lock the turn path takes: it reads the
  window through the callable it was given, and the only lock here guards a few
  attribute reads and writes, never an embedding call.
* While the refresh runs, the response says ``state: "updating"`` and
  ``current: false``; it never presents points of an older context as current. A
  failed embedding is ``state: "unavailable"`` with no points and a declared failure
  code recorded through the daemon's fault recording.

The payload holds vectors and counts only. ``version`` is a keyed hash of the context
(a random key per process), so it changes when the context changes and reveals
nothing of it. ``order`` is the chunk's position in the context, oldest first, so the
strip can colour old to new. Sentence vectors are kept in memory only: nothing of the
conversation is written to disk by this module.

The strip is off unless :data:`ENV_CONTEXT_STRIP` turns it on (D5 t23). Off, :meth:`read`
answers ``state: "off"`` with no points and reads no context, so no chunking or embedding
starts.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from embodiment.context_chunks import ChunkPoint, ContextChunker, EmbedFn

#: Declared failure codes (a release task declares them with the others).
STRIP_EMBED_FAILED = "context-strip-embed-failed"
STRIP_NO_EMBEDDER = "context-strip-no-embedder"
STRIP_REFRESH_FAILED = "context-strip-refresh-failed"

#: ``state`` values of the response.
STATE_READY = "ready"
STATE_EMPTY = "empty"
STATE_UPDATING = "updating"
STATE_PARTIAL = "partial"
STATE_UNAVAILABLE = "unavailable"
#: The switch is off: nothing is read, chunked or embedded (D5 t23, owner's rule).
STATE_OFF = "off"

#: The strip's switch (D5 t23; the owner's rule of 2026-12-15: an upgrade changes nothing Gwen
#: does, every new lane is off until the operator turns it on). Off, the route answers
#: :data:`STATE_OFF` and the page draws no strip. The words are the daemon's other switches'.
ENV_CONTEXT_STRIP = "EMBODIMENT_CONTEXT_STRIP"
ON_WORDS = frozenset({"1", "true", "yes", "on"})
OFF_WORDS = frozenset({"0", "off", "false", "no"})
TURN_ON_WITH = f"{ENV_CONTEXT_STRIP}=on"


def strip_switch(value: Optional[str]) -> bool:
    """:data:`ENV_CONTEXT_STRIP` read as the switch: off unless it says on."""
    return str(value or "").strip().lower() in ON_WORDS


def strip_switch_valid(value: Optional[str]) -> bool:
    """Whether the setting is unset or a word it knows; an invalid one reads as off."""
    word = str(value or "").strip().lower()
    return not word or word in ON_WORDS or word in OFF_WORDS


#: The context is not re-chunked more often than this (seconds).
MIN_REFRESH_INTERVAL_S = 5.0
#: At most this many points are served; past it the newest chunks are kept.
MAX_POINTS = 48
#: A vector's numbers are rounded to this many decimals (the payload stays small).
VECTOR_DECIMALS = 5
#: The width of ``version`` in hex characters.
VERSION_HEX_CHARS = 16

RecordFn = Callable[[str, str], None]
SourceFn = Callable[[], Sequence[str]]


@dataclass(frozen=True)
class _Snapshot:
    version: str
    state: str
    points: tuple[dict[str, Any], ...] = ()
    dimensions: int = 0
    pending: int = 0
    truncated: bool = False
    failure: Optional[str] = None


def _payload(snap: _Snapshot, version: str, current: bool, max_points: int) -> dict[str, Any]:
    return {
        "state": snap.state,
        "current": current,
        "version": version,
        "dimensions": snap.dimensions,
        "max_points": max_points,
        "truncated": snap.truncated,
        "pending": snap.pending,
        "failure": snap.failure,
        "points": [dict(p) for p in snap.points],
    }


class ContextStrip:
    """Serves the strip's points; chunks off the caller's thread."""

    def __init__(
        self,
        *,
        source: SourceFn,
        embed: Optional[EmbedFn],
        record: RecordFn,
        clock: Callable[[], float] = time.monotonic,
        spawn: Optional[Callable[[Callable[[], None]], Any]] = None,
        min_interval_s: float = MIN_REFRESH_INTERVAL_S,
        max_points: int = MAX_POINTS,
        chunker: Optional[ContextChunker] = None,
        enabled: bool = False,
        switch_valid: bool = True,
    ) -> None:
        #: What the daemon read from :data:`ENV_CONTEXT_STRIP`, and whether it was a known word.
        self._switch = (bool(enabled), bool(switch_valid))
        self._source = source
        self._record = record
        self._clock = clock
        self._spawn = spawn or _thread_spawn
        self._min_interval = max(0.0, float(min_interval_s))
        self._max_points = max(1, int(max_points))
        self._embed_failures = 0
        self._reads = 0
        self._refreshes = 0
        self._failures: dict[str, int] = {}
        self._chunker = chunker or (ContextChunker(self._counted(embed)) if embed else None)
        self._key = os.urandom(16)
        self._lock = threading.Lock()
        self._snap: Optional[_Snapshot] = None
        self._refreshing = False
        self._last_started: Optional[float] = None

    # -- the read (any thread, never blocks on an embedding) ----------------------------

    def read(self) -> dict[str, Any]:
        """The strip's points for the context as it is now. Never raises, never waits."""
        self._reads += 1
        if not self._switch[0]:
            return self._off()
        try:
            segments = [s for s in self._source() if isinstance(s, str)]
        except Exception as exc:  # noqa: BLE001  # the source is a seam
            self._fail(STRIP_REFRESH_FAILED, f"context: {type(exc).__name__}")
            segments = []
        text = "\n".join(segments).strip()
        version = self._version(text)
        if not text:
            snap = _Snapshot(version, STATE_EMPTY)
            self._store(snap)
            return _payload(snap, version, True, self._max_points)
        if self._chunker is None:
            self._fail(STRIP_NO_EMBEDDER, "no embedder is configured for the strip")
            snap = _Snapshot(version, STATE_UNAVAILABLE, failure=STRIP_NO_EMBEDDER)
            return _payload(snap, version, True, self._max_points)
        launch = False
        with self._lock:
            snap = self._snap
            same = snap is not None and snap.version == version
            retry = same and snap.state in (STATE_PARTIAL, STATE_UNAVAILABLE)
            if (not same or retry) and self._due():
                self._refreshing = True
                self._last_started = self._clock()
                launch = True
        if launch:
            self._spawn(lambda: self._refresh(text, version))
        if snap is not None and snap.version == version:
            # a partial answer (the rate cap held some sentences back) is not the whole context
            return _payload(snap, version, snap.state != STATE_PARTIAL, self._max_points)
        shown = _Snapshot(
            version,
            STATE_UPDATING,
            points=snap.points if snap and snap.state != STATE_EMPTY else (),
            dimensions=snap.dimensions if snap else 0,
        )
        return _payload(shown, version, False, self._max_points)

    # -- the refresh (its own thread) --------------------------------------------------

    def _off(self) -> dict[str, Any]:
        """The answer with the switch off: no context is read, nothing is chunked."""
        payload = _payload(_Snapshot("", STATE_OFF), "", True, self._max_points)
        payload["turn_on_with"] = TURN_ON_WITH
        return payload

    def _due(self) -> bool:
        if self._refreshing:
            return False
        if self._last_started is None:
            return True
        return self._clock() - self._last_started >= self._min_interval

    def _refresh(self, text: str, version: str) -> None:
        failures_before = self._embed_failures
        try:
            result = self._chunker.chunk(text) if self._chunker else None
        except Exception as exc:  # noqa: BLE001  # a worker thread must not die
            self._fail(STRIP_REFRESH_FAILED, f"chunk: {type(exc).__name__}")
            result = None
        if result is None:
            snap = _Snapshot(version, STATE_UNAVAILABLE, failure=STRIP_REFRESH_FAILED)
        else:
            failed = self._embed_failures - failures_before
            snap = self._snapshot(version, result.points, result.pending, failed)
            if snap.failure is not None:
                self._fail(STRIP_EMBED_FAILED, f"{failed} sentence embeddings gave no vector")
        with self._lock:
            self._refreshes += 1
            self._snap = snap
            self._refreshing = False

    def _snapshot(
        self, version: str, points: Sequence[ChunkPoint], pending: int, failed: int
    ) -> _Snapshot:
        if failed:  # an embedding that failed is declared, and no point stands for the context
            return _Snapshot(
                version, STATE_UNAVAILABLE, pending=pending, failure=STRIP_EMBED_FAILED
            )
        kept = points[-self._max_points :]
        served = tuple(
            {
                "order": p.index,
                "size": p.sentence_count,
                "vector": [round(x, VECTOR_DECIMALS) for x in p.vector],
            }
            for p in kept
        )
        state = STATE_PARTIAL if pending else STATE_READY
        return _Snapshot(
            version,
            state,
            points=served,
            dimensions=len(kept[0].vector) if kept else 0,
            pending=pending,
            truncated=len(kept) < len(points),
        )

    # -- status and helpers --------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """``status()["context_strip"]``: counters only, never a point or a word of context.

        ``enabled`` is the switch (:data:`ENV_CONTEXT_STRIP`), ``switch_valid`` whether its
        value was a known word, ``embedder`` whether an embedder is bound; ``state`` is the last
        snapshot's (``None`` before the first read); ``failures`` counts each declared code (in
        memory: zero at each start); ``embed_failures`` counts the sentence embeddings that gave
        no vector."""
        with self._lock:
            snap = self._snap
            return {
                "enabled": self._switch[0],
                "switch": ENV_CONTEXT_STRIP,
                "switch_valid": self._switch[1],
                "turn_on_with": TURN_ON_WITH,
                "embedder": self._chunker is not None,
                "state": snap.state if snap is not None else None,
                "refreshing": self._refreshing,
                "reads": self._reads,
                "refreshes": self._refreshes,
                "embed_failures": self._embed_failures,
                "failures": dict(self._failures),
            }

    def _fail(self, code: str, reason: str) -> None:
        """Count a declared failure code, then record it through the daemon's ledger."""
        with self._lock:
            self._failures[code] = self._failures.get(code, 0) + 1
        self._record(code, reason)

    def _store(self, snap: _Snapshot) -> None:
        with self._lock:
            if not self._refreshing:
                self._snap = snap

    def _version(self, text: str) -> str:
        digest = hmac.new(self._key, text.encode("utf-8"), hashlib.sha256).hexdigest()
        return digest[:VERSION_HEX_CHARS]

    def _counted(self, embed: Optional[EmbedFn]) -> EmbedFn:
        """*embed* that never raises and counts every call that gave no vector."""

        def call(sentence: str) -> Optional[Sequence[float]]:
            try:
                vector = embed(sentence) if embed else None
            except Exception:  # noqa: BLE001  # the embedder is a seam; counted below
                vector = None
            if not vector:
                self._embed_failures += 1
            return vector

        return call


def _thread_spawn(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="context-strip", daemon=True).start()


def context_segments(window: Sequence[Any], extras: str = "") -> list[str]:
    """The context's text in order, oldest first: the window's turns, then what recall,
    the mesh and the arrivals added to the last completion (*extras*)."""
    out: list[str] = []
    for message in window:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.extend(
                part["text"]
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
    if extras:
        out.append(extras)
    return out


def embed_with(embedder: Any, prompt: str) -> Optional[EmbedFn]:
    """An :data:`EmbedFn` over an ``EmbedderClient``-shaped object, or ``None`` without one."""
    if embedder is None:
        return None
    return lambda sentence: embedder.embed(sentence, prompt=prompt).vector
