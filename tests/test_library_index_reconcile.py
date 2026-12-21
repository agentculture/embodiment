"""Library index: reconcile and the catalog (split from ``test_library_index.py``)."""

import json
from dataclasses import dataclass

import pytest

from embodiment.library.index import IndexRefused
from tests._library_index_support import (
    FakeEmbed,
    P,
    _index,
    _meta,
    _vec,
)

# -- criterion 3: reconcile ---------------------------------------------------


def test_reconcile_reports_added_changed_removed(tmp_path):
    idx = _index(tmp_path)
    assert idx.reconcile([_meta("1"), _meta("2")]) == {
        "added": ["1", "2"],
        "changed": [],
        "removed": [],
    }
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    idx.upsert_item(_meta("2"), [P("a#0", None, "bravo")])
    result = idx.reconcile([_meta("2", sha="s2"), _meta("3")])
    assert result == {"added": ["3"], "changed": ["2"], "removed": ["1"]}


def test_a_dropped_item_loses_its_chunks_and_its_stored_text(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1"), _meta("2")])
    idx.upsert_item(_meta("1"), [P("a#0", "Secret heading", "alpha zuluword")])
    idx.upsert_item(_meta("2"), [P("a#0", None, "bravo")])
    assert "zuluword" in idx.path.read_text(encoding="utf-8")
    idx.reconcile([_meta("2")])
    on_disk = idx.path.read_text(encoding="utf-8")
    assert "zuluword" not in on_disk
    assert "Secret heading" not in on_disk
    assert "1" not in json.loads(on_disk)["items"]
    assert idx.item("1") is None
    assert idx.read_passage("1", "a#0") is None
    reloaded = _index(tmp_path)
    assert reloaded.item("1") is None


def test_a_changed_sha256_re_indexes(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha oldword")])
    assert idx.reconcile([_meta("1", sha="s2")])["changed"] == ["1"]
    before = len(embed.content)
    assert idx.upsert_item(_meta("1", sha="s2"), [P("a#0", None, "bravo newword")]) == 1
    assert len(embed.content) == before + 1
    (hit,) = idx.search(_vec("bravo"), kinds=None, limit=5, threshold=0.0)
    assert "newword" in hit.text
    # the upsert replaced the old version whole
    assert "oldword" not in idx.path.read_text(encoding="utf-8")
    assert idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.5) == []


def test_a_changed_item_stays_readable_until_its_new_version_is_indexed(tmp_path):
    """Review of PR #98 (2026-10-24): reconcile purged a changed item at once, and the
    re-index runs in later bounded ticks that can stop (embed_failed, the gate) -
    so a re-uploaded document vanished from search and the reader until then."""
    idx = _index(tmp_path)
    idx.reconcile([_meta("1", title="Old")])
    idx.upsert_item(_meta("1", title="Old"), [P("a#0", None, "alpha oldword")])
    assert idx.reconcile([_meta("1", sha="s2", title="New")])["changed"] == ["1"]
    (hit,) = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert "oldword" in hit.text
    assert hit.title == "Old", "the old passages keep the old metadata until replaced"
    assert idx.read_passage("1", "a#0")["text"] == "alpha oldword"
    assert _index(tmp_path).item("1")["sha256"] == "s1", "kept across a restart too"
    # still reported as changed until the new version lands, so the sync retries it
    assert idx.reconcile([_meta("1", sha="s2", title="New")])["changed"] == ["1"]


def test_a_changed_item_whose_re_embed_fails_keeps_the_old_version(tmp_path):
    calls = {"n": 0}
    embed = FakeEmbed()

    def flaky(text):
        calls["n"] += 1
        if calls["n"] > 2:
            raise RuntimeError("embedder down")
        return embed(text)

    idx = _index(tmp_path, flaky)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha oldword")])
    idx.reconcile([_meta("1", sha="s2")])
    meta = _meta("1", sha="s2")
    passages = [P("a#0", None, "bravo newword")]
    with pytest.raises(IndexRefused):
        idx.upsert_item(meta, passages)
    assert idx.item("1")["passages"][0]["text"] == "alpha oldword"


def test_upserting_a_changed_sha_directly_re_embeds(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1", sha="s2")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    assert idx.upsert_item(_meta("1", sha="s2"), [P("a#0", None, "bravo")]) == 1
    assert len(embed.content) == 2


def test_search_never_returns_an_id_absent_from_the_last_reconciled_catalog(tmp_path):
    idx = _index(tmp_path)
    # never reconciled: nothing is citable yet
    idx.upsert_item(_meta("9"), [P("a#0", None, "alpha")])
    assert idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0) == []
    idx.reconcile([_meta("9"), _meta("8")])
    idx.upsert_item(_meta("8"), [P("a#0", None, "alpha")])
    assert {h.item_id for h in idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)} == {
        "8",
        "9",
    }
    # an item upserted after the reconcile that the catalog does not name stays uncitable
    idx.upsert_item(_meta("77"), [P("a#0", None, "alpha")])
    ids = {h.item_id for h in idx.search(_vec("alpha"), kinds=None, limit=50, threshold=-1.0)}
    assert ids == {"8", "9"}
    idx.reconcile([_meta("8")])
    ids = {h.item_id for h in idx.search(_vec("alpha"), kinds=None, limit=50, threshold=-1.0)}
    assert ids == {"8"}


def test_the_reconciled_catalog_survives_a_restart(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    assert len(_index(tmp_path).search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)) == 1


def test_reconcile_refreshes_metadata_of_unchanged_items_without_embedding(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    before = len(embed.content)
    idx.reconcile([_meta("1", title="Renamed")])
    assert len(embed.content) == before
    (hit,) = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert hit.title == "Renamed"


def test_integer_ids_from_the_library_are_normalised_to_strings(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta(5)])
    idx.upsert_item(_meta(5), [P("a#0", None, "alpha")])
    (hit,) = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert hit.item_id == "5"
    assert idx.remove_item(5) is True


def test_catalog_entries_may_be_objects(tmp_path):
    @dataclass
    class Item:
        id: int
        sha256: str
        kind: str = "article"
        title: str = "T"
        created_at: str = "2026-10-01"

    idx = _index(tmp_path)
    assert idx.reconcile([Item(3, "x")])["added"] == ["3"]
    idx.upsert_item(Item(3, "x"), [P("a#0", None, "alpha")])
    assert idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)[0].item_id == "3"
