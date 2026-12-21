"""Library index: item kinds, books, newspapers (split from ``test_library_index.py``)."""

import ast
import json

import pytest

from embodiment.library import index as index_mod
from embodiment.library.index import DEFAULT_KINDS, DocumentIndex, IndexRefused
from tests._library_index_support import (
    FakeEmbed,
    P,
    _index,
    _meta,
    _vec,
)
from tests._package_sources import PackageSources

# -- criterion 4: kinds --------------------------------------------------------


def _three_kinds(tmp_path, **kw):
    idx = _index(tmp_path, **kw)
    metas = [_meta("t", kind="transcript"), _meta("a", kind="article"), _meta("b", kind="book")]
    idx.reconcile(metas)
    for meta in metas[:2]:
        idx.upsert_item(meta, [P("x#0", None, "alpha")])
    return idx, metas[2]


def test_default_kinds_are_transcripts_articles_newspapers_and_documents():
    """xteink gained a native ``newspaper`` kind (2026-10-24); culture-library files
    transcripts as ``document`` (d15). Both must be searched."""
    assert set(DEFAULT_KINDS) == {"transcript", "article", "newspaper", "document"}


def test_a_book_not_opted_in_is_refused_without_embedding(tmp_path):
    embed = FakeEmbed()
    idx, book = _three_kinds(tmp_path, embed=embed)
    before = len(embed.content)
    assert idx.wants(book) is False
    passages = [P("x#0", None, "alpha")]
    with pytest.raises(IndexRefused) as err:
        idx.upsert_item(book, passages)
    assert err.value.code == "book_not_opted_in"
    assert len(embed.content) == before
    ids = {h.item_id for h in idx.search(_vec("alpha"), kinds=("book",), limit=9, threshold=0.0)}
    assert ids == set()


def test_books_are_searched_only_when_opted_in_by_item_id(tmp_path):
    idx, book = _three_kinds(tmp_path, book_ids=["b"])
    assert idx.wants(book) is True
    idx.upsert_item(book, [P("x#0", None, "alpha")])
    default = {h.item_id for h in idx.search(_vec("alpha"), kinds=None, limit=9, threshold=0.0)}
    assert default == {"t", "a", "b"}
    only_books = idx.search(_vec("alpha"), kinds=("book",), limit=9, threshold=0.0)
    assert {h.item_id for h in only_books} == {"b"}
    transcripts = idx.search(_vec("alpha"), kinds=("transcript",), limit=9, threshold=0.0)
    assert {h.item_id for h in transcripts} == {"t"}


def test_a_book_whose_opt_in_is_withdrawn_is_not_searched(tmp_path):
    idx, book = _three_kinds(tmp_path, book_ids=["b"])
    idx.upsert_item(book, [P("x#0", None, "alpha")])
    narrowed = DocumentIndex(idx.path, embed=FakeEmbed(), model_tag="m1", book_ids=[])
    ids = {h.item_id for h in narrowed.search(_vec("alpha"), kinds=None, limit=9, threshold=0.0)}
    assert ids == {"t", "a"}


def test_newspapers_are_never_expired_by_the_index(tmp_path):
    idx = _index(tmp_path)
    old = _meta("5", title="Daily newspaper 2019-01-01", created_at="2019-01-01T06:00:00Z")
    idx.reconcile([old])
    idx.upsert_item(old, [P("n#0", "Jetson news", "alpha")])
    for _ in range(3):
        idx.reconcile([old])
    reloaded = _index(tmp_path)
    (hit,) = reloaded.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert hit.item_id == "5"
    assert hit.created_at == "2019-01-01T06:00:00Z"


def test_the_index_has_no_clock_so_nothing_can_expire_by_age():
    tree = ast.parse(PackageSources("library/index").read_text(encoding="utf-8"))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    imports = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    froms = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {"time", "datetime"} & (names | imports | froms)


def test_stats_counts_items_and_chunks(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1"), _meta("2")])
    idx.upsert_item(_meta("1"), [P("a#0", "A", "alpha"), P("a#1", "B", "bravo")])
    assert idx.stats() == {"items": 1, "chunks": 2, "catalog": 2}


def test_a_query_vector_of_the_wrong_size_matches_nothing(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    assert idx.search([1.0, 0.0], kinds=None, limit=5, threshold=-1.0) == []
    assert idx.search([], kinds=None, limit=5, threshold=-1.0) == []


# -- 2026-10-24 live finding: mastheads out-ranked the news -------------------
#
# Every daily paper opens with a masthead passage ("Daily newspaper" / the date,
# 10 characters). A question naming the paper matched those mastheads, so the
# model got five dates and no articles. Chunks now carry their item's title in
# the embedding, and fragments under MIN_CHUNK_CHARS are not searched.


def _paper(idx, item_id, day_word, body_word):
    meta = _meta(item_id, title=f"Daily newspaper {day_word}")
    idx.upsert_item(
        meta,
        [
            P(f"{item_id}#1", "Daily newspaper", day_word),  # the masthead: tiny
            P(f"{item_id}#3", "Jetson optimization", (f"{body_word} " * 20).strip()),
        ],
    )


def test_a_masthead_is_kept_for_reading_but_never_searched(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1"), _meta("2")])
    _paper(idx, "1", "golf", "alpha")
    _paper(idx, "2", "hotel", "bravo")
    hits = idx.search(_vec("golf"), kinds=None, limit=10, threshold=0.0)
    assert hits, "a question naming the paper finds something"
    assert all(len(h.text) >= index_mod.MIN_CHUNK_CHARS for h in hits)
    assert idx.read_passage("1", "1#1") is not None  # still readable in the reader


def test_a_question_naming_the_item_finds_that_items_content(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1"), _meta("2")])
    _paper(idx, "1", "golf", "alpha")
    _paper(idx, "2", "hotel", "bravo")
    best = idx.search(_vec("golf"), kinds=None, limit=1, threshold=0.0)[0]
    assert (best.item_id, best.anchor) == ("1", "1#3")  # the article, via the title


def test_every_chunk_is_embedded_as_content_and_in_its_items_context(tmp_path):
    embed = FakeEmbed()
    idx = _index(tmp_path, embed)
    idx.reconcile([_meta("1")])
    _paper(idx, "1", "golf", "alpha")
    content = [c for c in embed.calls if not c.startswith("Daily newspaper golf\n")]
    context = [c for c in embed.calls if c.startswith("Daily newspaper golf\n")]
    assert len(content) == len(context) == 1  # the masthead is not embedded at all
    assert context[0].endswith(content[0])


def test_a_content_question_scores_as_well_as_before_the_title_view(tmp_path):
    # Version 2 embedded the title view alone and lost content questions under the
    # threshold (measured live); the content view keeps their score whole.
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(
        _meta("1", title="golf hotel charlie delta echo"),
        [P("d#0", None, ("alpha " * 20).strip())],
    )
    [hit] = idx.search(_vec("alpha"), kinds=None, limit=5, threshold=0.0)
    assert hit.score > 0.99


def test_an_item_with_only_short_passages_is_still_searchable(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1")])
    idx.upsert_item(_meta("1"), [P("d#0", None, "alpha")])
    assert [h.anchor for h in idx.search(_vec("alpha"), kinds=None, limit=5)] == ["d#0"]


def test_an_index_built_at_an_older_version_re_indexes(tmp_path):
    path = tmp_path / "library" / "index.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 3, "model_tag": "m1", "catalog": ["1"], "items": {}}))
    idx = _index(tmp_path)
    assert index_mod.INDEX_VERSION == 4, "version 4 keeps links"
    assert any("re-indexing" in d for d in idx.degradations)


def test_has_item_matches_item_without_copying(tmp_path):
    """Review of PR #98 (2026-10-24): the catalog route tested existence with item()."""
    idx = _index(tmp_path)
    idx.upsert_item(_meta("1"), [P("a#0", None, "alpha")])
    assert idx.has_item("1") is False, "not citable before a reconcile, like item()"
    idx.reconcile([_meta("1"), _meta("2")])
    assert idx.has_item(1) is True
    assert idx.has_item("2") is False
    assert idx.has_item("1") == (idx.item("1") is not None)


def test_indexed_items_lists_metadata_only_for_citable_items(tmp_path):
    idx = _index(tmp_path)
    idx.reconcile([_meta("1"), _meta("2")])
    idx.upsert_item(_meta("1", title="One"), [P("a#0", None, "alpha secretword")])
    idx.upsert_item(_meta("77"), [P("a#0", None, "alpha")])  # never in the catalog
    (entry,) = _index(tmp_path).indexed_items()
    assert entry["id"] == "1"
    assert entry["title"] == "One"
    assert entry["kind"] == "article"
    assert "passages" not in entry
    assert "secretword" not in json.dumps(entry)


def test_item_day_prefers_the_titles_date_then_created_at():
    from embodiment.library.days import item_day

    assert item_day({"title": "Daily newspaper 2026-10-23", "created_at": "2026-10-24T06:00"}) == (
        "2026-10-23"
    )
    assert item_day({"title": "Morning", "created_at": "2026-10-24T06:00:00Z"}) == "2026-10-24"
    assert item_day({"title": "Morning"}) == ""


def test_item_kind_reads_an_issue_filed_as_an_article_as_a_newspaper():
    from embodiment.library.days import item_kind

    assert item_kind({"kind": "article", "title": "Daily newspaper 2026-10-23"}) == "newspaper"
    assert item_kind({"kind": "article", "title": "עיתון יומי"}) == "newspaper"
    assert item_kind({"kind": "Transcript", "title": "2026-10-24 kettle"}) == "transcript"


def test_item_kind_reads_a_dated_document_or_article_as_a_transcript():
    from embodiment.library.days import item_kind

    assert item_kind({"kind": "document", "title": "2026-10-24 warehouse"}) == "transcript"
    assert item_kind({"kind": "article", "title": "2026-10-15 kettle"}) == "transcript"
    assert item_kind({"kind": "document", "title": "Daily newspaper 2026-10-24"}) == "newspaper"
    assert item_kind({"kind": "document", "title": "ai-souls-article.md"}) == "document"
    assert item_kind({"kind": "book", "title": "2026-10-24 warehouse"}) == "book"


def test_passages_and_chunks_keep_their_links_and_hits_carry_them(tmp_path):
    idx = _index(tmp_path)
    meta = {"id": "1", "sha256": "s", "kind": "article", "title": "Daily newspaper 2026-10-24"}
    idx.reconcile([meta])
    idx.upsert_item(
        meta,
        [
            {
                "anchor": "a",
                "heading": "News",
                "text": "alpha alpha story one",
                "links": [("one", "https://example.org/1"), ("bad", "javascript:x")],
            },
            {
                "anchor": "b",
                "heading": "News",
                "text": "bravo story two",
                "links": [("two", "https://example.org/2"), ("again", "https://example.org/1")],
            },
        ],
    )
    assert idx.links_of("1") == {"https://example.org/1", "https://example.org/2"}
    assert idx.links_of("missing") == set()
    (hit,) = idx.search(FakeEmbed()("alpha"), limit=1)
    assert [url for _, url in hit.links] == ["https://example.org/1", "https://example.org/2"]


def test_a_utc_timestamp_is_dated_by_the_operators_local_day():
    """Review of PR #101: 01:00 local on the 25th is the 25th, not UTC's 24th."""
    from embodiment.library.days import LOCAL_ZONE, item_day

    if getattr(LOCAL_ZONE, "key", "") != "Asia/Jerusalem":
        pytest.skip("no tz database on this host")
    assert item_day({"title": "Morning", "created_at": "2026-10-24T22:30:00Z"}) == "2026-10-25"
    assert item_day({"title": "Morning", "created_at": "2026-10-24T08:00:00+00:00"}) == "2026-10-24"
    assert item_day({"title": "Morning", "created_at": "2026-10-24"}) == "2026-10-24"
