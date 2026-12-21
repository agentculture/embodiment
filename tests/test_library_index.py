"""Document index (plan task t3). Synthetic text and a fake embedder only; never the gateway."""

import os
import stat

import pytest

from embodiment.library import index as index_mod
from embodiment.library.index import MAX_CHUNK_CHARS, DocumentIndex, Hit, IndexRefused
from tests._library_index_support import (
    FakeEmbed,
    P,
    _index,
    _meta,
    _vec,
)

# -- criterion 1: the surface ------------------------------------------------


def test_search_returns_hits_with_every_named_field(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("7")])
    idx.upsert_item(
        _meta("7", title="Night shift"),
        [P("ch1.xhtml#p0", "Intro", "alpha alpha bravo", 12.0, 19.5, "Ori")],
    )
    hits = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert len(hits) == 1
    hit = hits[0]
    assert isinstance(hit, Hit)
    assert hit.item_id == "7"
    assert hit.title == "Night shift"
    assert hit.kind == "article"
    assert hit.created_at == "2026-10-20T08:00:00Z"
    assert hit.anchor == "ch1.xhtml#p0"
    assert "alpha alpha bravo" in hit.text
    assert hit.start_s == 12.0
    assert hit.end_s == 19.5
    assert 0.0 < hit.score <= 1.0


def test_search_orders_by_score_and_respects_limit_and_threshold(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1"), _meta("2"), _meta("3")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    idx.upsert_item(_meta("2"), [P("a#0", None, "alpha bravo charlie delta")])
    idx.upsert_item(_meta("3"), [P("a#0", None, "golf hotel")])
    hits = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert [h.item_id for h in hits][:2] == ["1", "2"]
    assert hits[0].score >= hits[1].score
    assert len(idx.search(_vec("alpha"), kinds=None, limit=1, threshold=0.0)) == 1
    strict = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.9)
    assert [h.item_id for h in strict] == ["1"]


def test_remove_item_purges_it(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha uniqueword")])
    assert idx.remove_item("1") is True
    assert idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0) == []
    assert "uniqueword" not in idx.path.read_text(encoding="utf-8")
    assert idx.remove_item("1") is False


def test_passage_duck_typing_accepts_mappings_too(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [{"anchor": "a#0", "heading": None, "text": "alpha"}])
    (hit,) = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert hit.anchor == "a#0"
    assert hit.start_s is None
    assert hit.end_s is None


def test_read_passage_and_item_return_stored_text(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", "H", "alpha"), P("a#1", "H", "bravo", 3.0, 4.0, "Gwen")])
    passage = idx.read_passage("1", "a#1")
    assert passage["text"] == "bravo"
    assert passage["speaker"] == "Gwen"
    assert idx.read_passage("1", "nope") is None
    assert idx.read_passage("404", "a#0") is None
    item = idx.item("1")
    assert item["title"] == "Item 1"
    assert [p["anchor"] for p in item["passages"]] == ["a#0", "a#1"]


# -- chunking ----------------------------------------------------------------


def test_chunks_join_passages_up_to_the_cap_on_passage_boundaries(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    passages = [P(f"d#{i}", "H", ("alpha " * 60).strip()) for i in range(10)]  # 359 chars each
    idx.upsert_item(_meta("1"), passages)
    assert len(embed.content) == 5  # two passages fit (719 + sep), a third would not
    assert all(len(t) <= MAX_CHUNK_CHARS + 50 for t in embed.calls)
    hits = idx.search(_vec("alpha"), kinds=None, limit=20, threshold=0.0)
    assert sorted(h.anchor for h in hits) == ["d#0", "d#2", "d#4", "d#6", "d#8"]


def test_a_heading_change_starts_a_new_chunk(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("d#0", "Jetson", "alpha"), P("d#1", "Isaac", "bravo")])
    assert len(embed.content) == 2


def test_an_oversized_passage_is_split_without_exceeding_the_cap(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("d#0", None, ("alpha " * 500).strip())])
    assert len(embed.content) >= 3
    hits = idx.search(_vec("alpha"), kinds=None, limit=20, threshold=0.0)
    assert {h.anchor for h in hits} == {"d#0"}
    assert all(len(h.text) <= MAX_CHUNK_CHARS for h in hits)


def test_chunk_timing_spans_its_passages(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1", kind="transcript")])
    idx.upsert_item(
        _meta("1", kind="transcript"),
        [P("t#0", None, "alpha", 1.0, 2.0, "A"), P("t#1", None, "bravo", 2.5, 6.0, "B")],
    )
    (hit,) = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert (hit.anchor, hit.start_s, hit.end_s) == ("t#0", 1.0, 6.0)


def test_an_empty_or_blank_item_embeds_nothing(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    assert idx.upsert_item(_meta("1"), [P("d#0", None, "   ")]) == 0
    assert embed.calls == []


# -- criterion 2: the file ----------------------------------------------------


def test_index_file_is_0600_under_the_callers_path(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    path = tmp_path / "library" / "index.json"
    assert idx.path == path
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def test_index_refuses_a_path_inside_an_eidetic_store(tmp_path):
    store_path = tmp_path / ".eidetic" / "memory" / "index.json"
    embed = FakeEmbed()
    with pytest.raises(ValueError):
        DocumentIndex(store_path, embed=embed, model_tag="m")


def test_one_atomic_write_per_upsert_not_per_chunk(tmp_path, monkeypatch):
    replaces = []
    real = os.replace
    monkeypatch.setattr(index_mod.os, "replace", lambda a, b: (replaces.append(b), real(a, b)))
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    replaces.clear()
    idx.upsert_item(_meta("1"), [P(f"d#{i}", f"H{i}", "alpha") for i in range(6)])
    assert len(embed.content) == 6
    assert len(replaces) == 1


def test_batch_defers_the_write_to_one_save(tmp_path, monkeypatch):
    replaces = []
    real = os.replace
    monkeypatch.setattr(index_mod.os, "replace", lambda a, b: (replaces.append(b), real(a, b)))
    idx = _index(tmp_path)
    with idx.batch():
        idx.reconcile([_meta("1"), _meta("2")])
        idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
        idx.upsert_item(_meta("2"), [P("a#0", None, "bravo")])
        assert replaces == []
    assert len(replaces) == 1


def test_unchanged_sha256_is_not_re_embedded_even_across_a_restart(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    passages = [P("a#0", None, "alpha"), P("a#1", "H2", "bravo")]
    assert idx.upsert_item(_meta("1"), passages) == 2
    assert len(embed.content) == 2
    assert idx.upsert_item(_meta("1"), passages) == 0
    assert len(embed.content) == 2
    again = _index(tmp_path, embed)
    assert again.upsert_item(_meta("1"), passages) == 0
    assert len(embed.content) == 2
    assert again.reconcile([_meta("1")]) == {"added": [], "changed": [], "removed": []}
    assert len(again.search(_vec("alpha"), kinds=None, limit=5, threshold=0.5)) == 1


def test_a_different_model_tag_on_disk_is_not_trusted(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    other = DocumentIndex(idx.path, embed=embed, model_tag="m2")
    assert other.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0) == []
    assert other.reconcile([_meta("1")])["added"] == ["1"]
    assert other.degradations


def test_a_corrupt_file_degrades_to_empty_without_raising(tmp_path):
    path = tmp_path / "library" / "index.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    idx = DocumentIndex(path, embed=FakeEmbed(), model_tag="m1")
    assert idx.degradations
    assert "unreadable" in idx.degradations[0]
    assert idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0) == []


def test_an_embed_failure_stores_nothing_partial_and_raises_a_typed_refusal(tmp_path):
    calls = []

    def flaky(text):
        calls.append(text)
        if len(calls) == 2:
            raise OSError("lane down")
        return _vec("alpha")

    idx = _index(tmp_path, flaky)
    idx.reconcile([_meta("1")])
    meta = _meta("1")
    passages = [P("a#0", "A", "alpha"), P("a#1", "B", "bravo")]
    with pytest.raises(IndexRefused) as err:
        idx.upsert_item(meta, passages)
    assert err.value.code == "embed_failed"
    assert idx.item("1") is None
    assert idx.reconcile([_meta("1")])["added"] == ["1"]


def test_a_non_numeric_vector_is_an_embed_failure(tmp_path):
    idx = _index(tmp_path, lambda text: None)
    idx.reconcile([_meta("1")])
    meta = _meta("1")
    passages = [P("a#0", None, "alpha")]
    with pytest.raises(IndexRefused) as err:
        idx.upsert_item(meta, passages)
    assert err.value.code == "embed_failed"


def test_an_item_without_id_or_sha_is_refused(tmp_path):
    idx = _index(tmp_path)
    passages = [P("a#0", None, "alpha")]
    with pytest.raises(IndexRefused) as err:
        idx.upsert_item({"id": "1"}, passages)
    assert err.value.code == "bad_item"
