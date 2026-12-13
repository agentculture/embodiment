"""Context chunker: fake embedder only, no network, synthetic text."""

import hashlib
import inspect
import math

import pytest

from embodiment import context_chunks
from embodiment.context_chunks import (
    DEFAULT_THRESHOLD,
    MAX_EMBEDS_PER_MINUTE,
    RATE_WINDOW_SECONDS,
    ChunkPoint,
    ContextChunker,
    cosine,
    split_sentences,
)
from embodiment.vectors import VectorCache

DIMS = 32
CATS = "The cat sat. The cat purred. The cat slept."
ROCKETS = "A rocket flew. A rocket landed. A rocket burned."
CONTEXT = f"{CATS} {ROCKETS}"


def fake_embed(text):
    """Deterministic bag-of-words vector: sentences sharing words are close."""
    vec = [0.0] * DIMS
    for word in text.lower().replace(".", "").split():
        digest = hashlib.sha256(word.encode()).digest()
        vec[digest[0] % DIMS] += 1.0
    return vec


class CountingEmbedder:
    def __init__(self):
        self.texts = []

    def __call__(self, text):
        self.texts.append(text)
        return fake_embed(text)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def counts(result):
    return [p.sentence_count for p in result.points]


def test_split_sentences():
    assert split_sentences("One. Two!  Three?\nFour") == ["One.", "Two!", "Three?", "Four"]


def test_split_drops_blank_pieces():
    assert split_sentences(" ...\n\n ") == []


def test_cosine_of_a_nan_norm_is_zero():
    assert cosine([float("nan"), 1.0], [1.0, 1.0]) == pytest.approx(0.0)


def test_cosine_of_an_infinite_norm_is_zero():
    assert cosine([float("inf"), 1.0], [1.0, 1.0]) == pytest.approx(0.0)


def test_cosine_basics():
    assert math.isclose(cosine([1, 0], [1, 0]), 1.0)
    assert cosine([1, 0], [0, 1]) == 0.0
    assert cosine([0, 0], [1, 0]) == 0.0
    assert cosine([1], [1, 2]) == 0.0


def test_boundary_falls_where_the_topic_changes():
    chunker = ContextChunker(fake_embed, threshold=0.5)
    assert counts(chunker.chunk(CONTEXT)) == [3, 3]


def test_threshold_one_splits_every_different_sentence():
    chunker = ContextChunker(fake_embed, threshold=0.999)
    assert sum(counts(chunker.chunk(CONTEXT))) == 6
    assert len(chunker.chunk(CONTEXT).points) > 2


def test_threshold_zero_gives_one_chunk_up_to_the_size_cap():
    chunker = ContextChunker(fake_embed, threshold=0.0, max_chunk_sentences=4)
    assert counts(chunker.chunk(CONTEXT)) == [4, 2]


def test_character_cap_closes_a_chunk():
    chunker = ContextChunker(fake_embed, threshold=0.0, max_chunk_chars=20)
    assert counts(chunker.chunk(CONTEXT)) == [2, 2, 2]


def test_same_context_and_threshold_give_the_same_chunks():
    one = ContextChunker(fake_embed, threshold=0.5).chunk(CONTEXT)
    two = ContextChunker(fake_embed, threshold=0.5).chunk(CONTEXT)
    assert one == two


def test_changed_context_changes_the_points():
    chunker = ContextChunker(fake_embed, threshold=0.5)
    first = chunker.chunk(CONTEXT)
    second = chunker.chunk(CATS)
    assert counts(second) == [3]
    assert first.points != second.points


def test_points_are_exactly_the_chunks():
    result = ContextChunker(fake_embed, threshold=0.5).chunk(CONTEXT)
    assert [p.index for p in result.points] == [0, 1]
    assert all(len(p.vector) == DIMS for p in result.points)


def test_repeated_sentence_is_embedded_once():
    embedder = CountingEmbedder()
    chunker = ContextChunker(embedder, threshold=0.5)
    chunker.chunk("The cat sat. The cat sat. The cat sat.")
    chunker.chunk("The cat sat.")
    assert embedder.texts == ["The cat sat."]


def test_second_pass_over_same_context_embeds_nothing():
    embedder = CountingEmbedder()
    chunker = ContextChunker(embedder, threshold=0.5)
    chunker.chunk(CONTEXT)
    seen = len(embedder.texts)
    chunker.chunk(CONTEXT)
    assert len(embedder.texts) == seen


def test_disk_cache_serves_a_new_chunker(tmp_path):
    cache = VectorCache(tmp_path)
    ContextChunker(fake_embed, cache=cache).chunk(CATS)
    embedder = CountingEmbedder()
    ContextChunker(embedder, cache=VectorCache(tmp_path)).chunk(CATS)
    assert embedder.texts == []


def test_cap_is_a_named_constant():
    assert MAX_EMBEDS_PER_MINUTE > 0
    assert isinstance(DEFAULT_THRESHOLD, float)


def test_cap_per_minute_leaves_sentences_pending():
    chunker = ContextChunker(fake_embed, max_embeds_per_minute=2, clock=Clock())
    result = chunker.chunk(CONTEXT)
    assert (result.embedded, result.pending, result.complete) == (2, 4, False)
    assert chunker.embed_calls == 2


def test_cap_frees_after_the_minute_and_completes():
    clock = Clock()
    chunker = ContextChunker(fake_embed, max_embeds_per_minute=3, clock=clock)
    chunker.chunk(CONTEXT)
    clock.now += RATE_WINDOW_SECONDS
    result = chunker.chunk(CONTEXT)
    assert result.complete
    assert sum(counts(result)) == 6


def test_cap_blocks_inside_the_minute():
    clock = Clock()
    chunker = ContextChunker(fake_embed, max_embeds_per_minute=1, clock=clock)
    chunker.chunk("One thing. Two things.")
    clock.now += RATE_WINDOW_SECONDS - 1
    chunker.chunk("One thing. Two things.")
    assert chunker.embed_calls == 1


def test_yields_to_recall():
    busy = {"on": True}
    embedder = CountingEmbedder()
    chunker = ContextChunker(embedder, recall_busy=lambda: busy["on"])
    result = chunker.chunk(CATS)
    assert embedder.texts == []
    assert result.pending == 3
    assert result.points == ()
    busy["on"] = False
    assert chunker.chunk(CATS).complete


def test_recall_busy_still_serves_cached_sentences():
    busy = {"on": False}
    chunker = ContextChunker(fake_embed, recall_busy=lambda: busy["on"])
    chunker.chunk(CATS)
    busy["on"] = True
    assert chunker.chunk(CATS).complete


def test_failed_embed_is_pending_not_an_error():
    chunker = ContextChunker(lambda text: None)
    result = chunker.chunk(CATS)
    assert (result.complete, result.pending, result.points) == (False, 3, ())


def test_non_finite_vector_is_refused():
    chunker = ContextChunker(lambda text: [float("nan"), 1.0])
    assert chunker.chunk(CATS).pending == 3


def test_mismatched_dimension_is_pending():
    sizes = iter([2, 3])
    chunker = ContextChunker(lambda text: [1.0] * next(sizes))
    assert chunker.chunk("Alpha one. Beta two.").pending == 1


def test_empty_context_has_no_points():
    result = ContextChunker(fake_embed).chunk("")
    assert (result.points, result.complete) == ((), True)


def test_pending_sentence_joins_the_open_chunk():
    chunker = ContextChunker(fake_embed, threshold=0.5, max_embeds_per_minute=1, clock=Clock())
    result = chunker.chunk(CATS)
    assert counts(result) == [3]


def test_no_text_leaves_with_a_vector():
    fields = set(ChunkPoint.__dataclass_fields__)
    assert fields == {"index", "sentence_count", "vector"}
    result = ContextChunker(fake_embed).chunk(CONTEXT)
    blob = repr(result)
    assert "cat" not in blob
    assert "rocket" not in blob


def test_module_has_no_network_import():
    source = inspect.getsource(context_chunks)
    assert "urllib" not in source
    assert "socket" not in source


def _distinct(n):
    return " ".join(f"Word{i} stands alone." for i in range(n))


def test_the_memo_never_exceeds_its_bound(monkeypatch):
    monkeypatch.setattr(context_chunks, "MAX_MEMO_SENTENCES", 5)
    chunker = ContextChunker(fake_embed, max_embeds_per_minute=1000)
    chunker.chunk(_distinct(20))
    assert len(chunker._memo) == 5


def test_a_recent_sentence_survives_and_an_old_one_is_evicted(monkeypatch):
    monkeypatch.setattr(context_chunks, "MAX_MEMO_SENTENCES", 3)
    embedder = CountingEmbedder()
    chunker = ContextChunker(embedder, max_embeds_per_minute=1000)
    chunker.chunk("Alpha one. Bravo two. Charlie three.")
    chunker.chunk("Alpha one.")  # alpha is now the most recently used
    chunker.chunk("Delta four.")  # evicts bravo, the least recently used
    embedder.texts.clear()
    chunker.chunk("Alpha one.")
    assert embedder.texts == []
    chunker.chunk("Bravo two.")
    assert embedder.texts == ["Bravo two."]


def test_an_evicted_sentence_comes_from_the_persistent_cache_when_given(monkeypatch, tmp_path):
    monkeypatch.setattr(context_chunks, "MAX_MEMO_SENTENCES", 1)
    embedder = CountingEmbedder()
    chunker = ContextChunker(embedder, max_embeds_per_minute=1000, cache=VectorCache(tmp_path))
    chunker.chunk("Alpha one. Bravo two.")
    embedder.texts.clear()
    result = chunker.chunk("Alpha one.")
    assert embedder.texts == []
    assert result.complete
