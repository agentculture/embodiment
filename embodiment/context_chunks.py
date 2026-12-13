"""The context chunker (D5 task t11): a context cut into chunks by meaning.

The still strip on Gwen's page shows one dot per chunk of the context a live
conversation's completion is given. This module is pure: no daemon wiring, no
network. The embed function is injected.

The stated rule (the chunk boundaries come from nothing else):

1. The context is cut into sentences by :func:`split_sentences` (a sentence
   ends at ``.``, ``!``, ``?`` or a newline; blank pieces are dropped).
2. Going in order, a sentence joins the open chunk when its cosine similarity
   to the chunk's centroid (the mean of the chunk's sentence vectors) is at
   least ``threshold``; otherwise it opens a new chunk.
3. A chunk also closes at ``max_chunk_sentences`` sentences or
   ``max_chunk_chars`` characters, whatever the similarity.

The same sentence vectors and the same threshold always give the same chunks.

Cost is bounded (spec c83, obligation o16):

* A sentence is embedded once: vectors are cached by the sentence's hash
  (:class:`embodiment.vectors.VectorCache` may back the cache; the default
  is in memory).
* Embedding calls are capped at :data:`MAX_EMBEDS_PER_MINUTE` per rolling
  minute, and none starts while ``recall_busy()`` says a turn's own recall is
  running: the strip yields to recall. The chunker never sleeps and never
  waits; a sentence it could not embed is *pending*, and the result says
  ``complete=False`` so the caller asks again later (cached sentences cost
  nothing then).
* A :class:`ChunkPoint` carries a vector and counts, never text: no chunk
  text leaves this module together with its vector.

:data:`DEFAULT_THRESHOLD` is a placeholder; its measured value is set later
from the rig, like the recall threshold.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable, Optional, Protocol, Sequence

#: Placeholder similarity threshold; the measured value is set by the latency session.
DEFAULT_THRESHOLD = 0.7
#: A chunk closes at this many sentences.
DEFAULT_MAX_CHUNK_SENTENCES = 8
#: A chunk closes at this many characters.
DEFAULT_MAX_CHUNK_CHARS = 1200
#: The cap on embedding calls for the strip, per rolling minute.
MAX_EMBEDS_PER_MINUTE = 30
RATE_WINDOW_SECONDS = 60.0
#: The in-memory memo keeps at most this many sentence vectors; past it the least recently
#: used goes. The number is a choice, not a measurement: a vector is a few KB, so this holds
#: the memo to a few tens of MB on a daemon that runs for weeks, and far more than one
#: context has sentences. An evicted sentence comes back from the persistent cache or is
#: embedded again.
MAX_MEMO_SENTENCES = 4096

# Linear: one character class, no nesting.
_SENTENCE_END = re.compile(r"[^.!?\n]+[.!?]*")

EmbedFn = Callable[[str], Optional[Sequence[float]]]


class VectorStore(Protocol):
    """What the chunker needs of a vector cache (``VectorCache`` fits)."""

    def get(self, text: str) -> Optional[list[float]]: ...

    def put(self, text: str, vector: list[float], record_id: Optional[str] = None) -> None: ...


def split_sentences(text: str) -> list[str]:
    """Cut *text* into stripped, non-empty sentences (see the module rule)."""
    return [piece.strip() for piece in _SENTENCE_END.findall(text) if piece.strip(" .!?\t\r")]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity; 0.0 for a zero vector, unequal lengths, or a norm that is not a
    positive finite number."""
    if len(a) != len(b):
        return 0.0
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    if math.isfinite(norm) and norm > 0.0:
        return sum(x * y for x, y in zip(a, b)) / norm
    return 0.0


@dataclass(frozen=True)
class ChunkPoint:
    """One dot of the strip: a vector and counts, never text."""

    index: int
    sentence_count: int
    vector: tuple[float, ...]


@dataclass(frozen=True)
class ChunkResult:
    """The points of a context; ``complete`` is False while sentences are pending."""

    points: tuple[ChunkPoint, ...]
    complete: bool
    pending: int
    embedded: int


class _Chunk:
    def __init__(self) -> None:
        self.sentences = 0
        self.chars = 0
        self._sum: list[float] = []
        self._vectors = 0

    @property
    def has_vectors(self) -> bool:
        return self._vectors > 0

    def centroid(self) -> list[float]:
        return [x / self._vectors for x in self._sum]

    def add(self, text: str, vector: Optional[Sequence[float]]) -> None:
        self.sentences += 1
        self.chars += len(text)
        if vector is None:
            return
        if not self._sum:
            self._sum = [0.0] * len(vector)
        self._sum = [s + x for s, x in zip(self._sum, vector)]
        self._vectors += 1

    def full(self, max_sentences: int, max_chars: int) -> bool:
        return self.sentences >= max_sentences or self.chars >= max_chars


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean(vector: Optional[Sequence[float]]) -> Optional[list[float]]:
    if not vector:
        return None
    out = [float(x) for x in vector]
    return out if all(math.isfinite(x) for x in out) else None


class ContextChunker:
    """Cuts a context into :class:`ChunkPoint` s with an injected embed function."""

    def __init__(
        self,
        embed: EmbedFn,
        *,
        threshold: float = DEFAULT_THRESHOLD,
        max_chunk_sentences: int = DEFAULT_MAX_CHUNK_SENTENCES,
        max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
        max_embeds_per_minute: int = MAX_EMBEDS_PER_MINUTE,
        cache: Optional[VectorStore] = None,
        recall_busy: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._embed = embed
        self.threshold = threshold
        self._max_sentences = max(1, max_chunk_sentences)
        self._max_chars = max(1, max_chunk_chars)
        self._cap = max(0, max_embeds_per_minute)
        self._store = cache
        self._recall_busy = recall_busy
        self._clock = clock
        self._memo: OrderedDict[str, list[float]] = OrderedDict()
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()
        self.embed_calls = 0

    def _admit(self) -> bool:
        """True and one call recorded when the cap and recall both allow an embed."""
        if self._recall_busy():
            return False
        now = self._clock()
        with self._lock:
            while self._calls and now - self._calls[0] >= RATE_WINDOW_SECONDS:
                self._calls.popleft()
            if len(self._calls) >= self._cap:
                return False
            self._calls.append(now)
            self.embed_calls += 1
        return True

    def _vector(self, sentence: str, dims: list[int]) -> Optional[list[float]]:
        key = _hash(sentence)
        vec = self._memo_get(key)
        if vec is None and self._store is not None:
            vec = _clean(self._store.get(sentence))
        if vec is None:
            if not self._admit():
                return None
            vec = _clean(self._embed(sentence))
            if vec is None:
                return None
            if self._store is not None:
                self._store.put(sentence, vec)
        if dims and len(vec) != dims[0]:
            return None
        if not dims:
            dims.append(len(vec))
        self._memo_put(key, vec)
        return vec

    def _memo_get(self, key: str) -> Optional[list[float]]:
        with self._lock:
            vec = self._memo.get(key)
            if vec is not None:
                self._memo.move_to_end(key)
            return vec

    def _memo_put(self, key: str, vec: list[float]) -> None:
        with self._lock:
            self._memo[key] = vec
            self._memo.move_to_end(key)
            while len(self._memo) > MAX_MEMO_SENTENCES:
                self._memo.popitem(last=False)

    def chunk(self, context: str) -> ChunkResult:
        """Cut *context* into points. Never sleeps; unembedded sentences are pending."""
        sentences = split_sentences(context)
        dims: list[int] = []
        closed: list[_Chunk] = []
        current = _Chunk()
        pending = embedded = 0
        for sentence in sentences:
            vec = self._vector(sentence, dims)
            if vec is None:
                pending += 1
            else:
                embedded += 1
            if current.sentences and self._starts_new(current, vec):
                closed.append(current)
                current = _Chunk()
            current.add(sentence, vec)
        if current.sentences:
            closed.append(current)
        points = tuple(
            ChunkPoint(i, c.sentences, tuple(c.centroid()))
            for i, c in enumerate(k for k in closed if k.has_vectors)
        )
        return ChunkResult(points, pending == 0, pending, embedded)

    def _starts_new(self, chunk: _Chunk, vec: Optional[Sequence[float]]) -> bool:
        if chunk.full(self._max_sentences, self._max_chars):
            return True
        if vec is None or not chunk.has_vectors:
            return False
        return cosine(chunk.centroid(), vec) < self.threshold
