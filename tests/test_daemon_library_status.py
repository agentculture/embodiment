"""The daemon's library wiring: the status, the page routes and a failed retrieve."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.library import tools as library_tools
from embodiment.library.retrieve import RetrieveClient
from tests import _daemon_library_support as _support
from tests._daemon_library_support import (
    TRANSCRIPT,
    ByTurn,
    FakeLibrary,
    FakeRetrieve,
    ToolScript,
    _build,
    _call,
    _chunk_sha,
    _item,
    _lane,
    _library,
)
from tests.test_daemon_app import REPLY

harness = _support.harness


# ── criterion 4 (t13) / embodiment#107 criteria 2, 3, 5: status and the page routes ──


class TestStatusAndRoutes:
    def test_status_carries_the_catalog_and_the_retrieve_counters_and_no_index(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript(_call("search_library", query="golf"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script)
        h.app.controls().chat("golf?")
        block = h.app.status()["library"]
        assert block["configured"] is True
        assert block["catalog_items"] == 2
        assert isinstance(block["last_listed_at"], float)
        assert block["calls"] == 1
        assert block["calls_ok"] == 1
        assert block["failures_by_code"] == {}
        assert block["last_latency_s"] == 0.001
        for gone in ("items_indexed", "chunks", "last_sync_at", "similarity_threshold"):
            assert gone not in block, gone
        assert set(block["worker"]) == {"running", "interval_s", "todo_interval_s"}
        assert "tick_budget_s" not in json.dumps(block)

    def test_a_silent_library_shows_zeros_not_health(self, harness: Any, tmp_path: Path) -> None:
        h = _build(harness, tmp_path)
        block = h.app.status()["library"]
        assert (block["calls"], block["calls_ok"], block["last_latency_s"]) == (0, 0, None)

    def test_the_catalog_route_is_the_live_list(self, harness: Any, tmp_path: Path) -> None:
        book = _item(30, kind="book", title="A book")
        library = _library()
        library.items[book] = [{"text": "golf"}]
        library.items[_item(59, kind="todo", title="2026-10-23 list")] = b"- [ ] x\n"
        h = _build(harness, tmp_path, library=library)
        listed = h.app.controls().library_list()
        by_id = {i["id"]: i for i in listed["items"]}
        assert set(by_id) == {"13", "9", "30", "59"}
        assert by_id["9"] == {
            "id": "9",
            "title": "Standup",
            "kind": "transcript",
            "created_at": "2026-10-20T08:00:00Z",
            "indexed": True,
        }
        assert by_id["59"]["indexed"] is False, "retrieve never answers a to-do list"
        assert listed["listed_at"] == h.app.status()["library"]["last_listed_at"]
        library.items[_item(31, title="landed")] = [{"text": "new"}]
        assert "31" not in {i["id"] for i in h.app.controls().library_list()["items"]}
        assert h.app._catalog_tick() is None
        assert "31" in {i["id"] for i in h.app.controls().library_list()["items"]}

    def test_the_catalog_is_listed_on_its_own_bounded_clock(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        h = _build(harness, tmp_path, library=library, tick=False)
        h.app._todo_source = None  # this test is about the catalog's clock alone
        now = [0.0]
        due = app_module._LibraryDue()
        interval = h.app._library.interval_s
        assert interval == app_module.LIBRARY_CATALOG_INTERVAL_S == 60.0
        assert h.app._library_step(due, lambda: now[0]) == pytest.approx(interval)
        assert library.listed == [None]
        now[0] = interval - 1
        assert h.app._library_step(due, lambda: now[0]) == pytest.approx(1.0)
        assert library.listed == [None]
        now[0] = interval
        h.app._library_step(due, lambda: now[0])
        assert library.listed == [None, None]

    def test_a_failed_listing_keeps_the_last_good_list_and_says_when_it_was_listed(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        h = _build(harness, tmp_path, library=library)
        listed_at = h.app.status()["library"]["last_listed_at"]
        library.list_error = "library_unreachable"
        assert h.app._catalog_tick() == "library_unreachable"
        assert h.app._catalog_tick() == "library_unreachable"
        block = h.app.status()["library"]
        assert block["last_listed_at"] == listed_at
        assert block["catalog_items"] == 2
        assert block["catalog_failures_by_code"] == {"library_unreachable": 2}
        assert h.ledger_codes().count(app_module.APP_LIBRARY_DEGRADED) == 1, "one per transition"
        # the kept list is served, marked stale with the failure's code (code review of #110)
        kept = h.app.controls().library_list()
        assert len(kept["items"]) == 2
        assert kept["stale"] == "library_unreachable"
        assert kept["listed_at"] == listed_at
        # the kept list still serves the reader and the tools' item metas
        assert h.app.controls().library_get(9)["item"]["title"] == "Standup"
        library.list_error = None
        assert h.app._catalog_tick() is None
        assert len(h.app.controls().library_list()["items"]) == 2
        assert "stale" not in h.app.controls().library_list()
        online = [e.data for e in h.events("state") if e.data.get("component") == "library"]
        assert online
        assert online[-1]["status"] == "online"

    def test_the_item_route_serves_the_readers_paragraphs_from_text(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        library.items[_item(30, kind="book", title="A book")] = [
            {"heading": "One", "text": "first  paragraph, byte for byte‏"},
            {"heading": "One", "text": "second"},
            {"heading": "Two", "text": "third"},
        ]
        h = _build(harness, tmp_path, library=library)
        got = h.app.controls().library_get(30)
        assert got["item"] == {
            "id": "30",
            "title": "A book",
            "kind": "book",
            "author": "synthetic",
            "created_at": "2026-10-20T08:00:00Z",
        }
        assert [(p["anchor"], p["heading"], p["text"]) for p in got["passages"]] == [
            ("s0.p0", "One", "first  paragraph, byte for byte‏"),
            ("s0.p1", "One", "second"),
            ("s1.p0", "Two", "third"),
        ]
        assert all(p["start_s"] is None and p["speaker"] == "" for p in got["passages"])
        assert h.app.controls().library_get(404) is None
        assert library.texts == ["30"]
        h.app.controls().library_get(30)
        assert library.texts == ["30"], "the one provider caches by (id, sha256)"
        assert h.app.status()["library"]["documents"]["hits"] == 1

    def test_a_replaced_item_is_fetched_again(self, harness: Any, tmp_path: Path) -> None:
        library = _library()
        h = _build(harness, tmp_path, library=library)
        h.app.controls().library_get(9)
        library.replace(TRANSCRIPT, [{"text": "bravo bravo"}], sha="s2")
        assert h.app._catalog_tick() is None
        got = h.app.controls().library_get(9)
        assert [p["text"] for p in got["passages"]] == ["bravo bravo"]
        assert library.texts == ["9", "9"]

    def test_the_document_cache_is_bounded(self, harness: Any, tmp_path: Path) -> None:
        over = app_module.LIBRARY_DOCUMENT_CACHE_ITEMS + 3
        library = FakeLibrary({_item(n): [{"text": f"item {n}"}] for n in range(1, over + 1)})
        h = _build(harness, tmp_path, library=library)
        for n in range(1, over + 1):
            h.app.controls().library_get(n)
        assert h.app.status()["library"]["documents"]["cached"] == (
            app_module.LIBRARY_DOCUMENT_CACHE_ITEMS
        )

    def test_the_search_route_answers_through_retrieve(self, harness: Any, tmp_path: Path) -> None:
        library = _library()
        retrieve = FakeRetrieve(library)
        h = _build(harness, tmp_path, lane=_lane(library, retrieve))
        hits = h.app.controls().library_search("hotel")["hits"]
        assert retrieve.seen[-1]["query"] == "hotel"
        assert retrieve.seen[-1]["k"] == app_module.LIBRARY_SEARCH_LIMIT
        assert [(x["item_id"], x["anchor"], x["chunk_no"]) for x in hits] == [("13", "s0.p0", 0)]
        assert hits[0]["chunk_sha"] == _chunk_sha("hotel hotel bridge")
        assert hits[0]["created_at"] == "2026-10-01T06:00:00Z"
        assert hits[0]["text"] == "hotel hotel bridge"
        assert h.app.controls().library_search("nothing matches")["hits"] == []

    @pytest.mark.parametrize("route", ["list", "get", "search"])
    def test_each_route_is_503_library_unavailable_with_the_library_down(
        self, harness: Any, tmp_path: Path, route: str
    ) -> None:
        library = _library()
        retrieve = FakeRetrieve(library)
        h = _build(harness, tmp_path, lane=_lane(library, retrieve), tick=False)
        library.list_error = library.text_error = "library_unreachable"
        retrieve.error = "library_unavailable"
        h.app._catalog_tick()
        controls = h.app.controls()
        result = {
            "list": controls.library_list,
            "get": lambda: controls.library_get(9),
            "search": lambda: controls.library_search("hotel"),
        }[route]()
        assert result["code"] == "library_unavailable"
        status, body = _http_route(controls, route)
        assert status == 503
        assert body["code"] == "library_unavailable"

    def test_the_reader_is_503_when_only_text_fails(self, harness: Any, tmp_path: Path) -> None:
        library = _library()
        h = _build(harness, tmp_path, library=library)
        library.text_error = "library_timeout"
        assert h.app.controls().library_get(9) == {"code": "library_unavailable"}
        assert h.app.status()["library"]["documents"]["failures_by_code"] == {"library_timeout": 1}
        assert h.ledger_codes().count(app_module.APP_LIBRARY_DEGRADED) == 1


def _http_route(controls: Any, route: str) -> tuple[int, dict[str, Any]]:
    """One library route through the real HTTP server, behind its guard."""
    from embodiment.http import server as s
    from tests._http_server_support import build as build_server

    path = {"list": "/api/library", "get": "/api/library/9", "search": "/api/library/search?q=x"}
    built = build_server(
        controls=s.Controls(
            library_list=controls.library_list,
            library_get=controls.library_get,
            library_search=controls.library_search,
        )
    )
    try:
        status, body = built.request("GET", path[route], hdrs=built.headers())
        return status, json.loads(body)
    finally:
        built.server.shutdown(2.0)


# ── embodiment#107 criterion 3: a failed retrieve is a fixed fault, counted, recorded ──


class _ClosedPort:
    """A loopback port nothing listens on: the library is stopped."""

    def __init__(self) -> None:
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.url = f"http://127.0.0.1:{sock.getsockname()[1]}"

    def close(self) -> None:
        return None


class TestAFailedRetrieveIsAFixedFault:
    @pytest.mark.parametrize(
        "scenario, code",
        [
            ("stopped", "library_unavailable"),
            ("rag_unavailable", "rag_unavailable"),
            ("hanging", "library_timeout"),
        ],
    )
    def test_a_typed_search_turn_still_replies(
        self, harness: Any, tmp_path: Path, scenario: str, code: str
    ) -> None:
        from tests.test_library_retrieve import _Fake

        deadline = 0.3
        server: Any = _ClosedPort() if scenario == "stopped" else _Fake()
        try:
            if scenario == "rag_unavailable":
                server.status, server.body = 503, json.dumps({"error": "rag_unavailable"})
            if scenario == "hanging":
                server.delay = 1.5
            retrieve = RetrieveClient(server.url, "synthetic-key", deadline=deadline)
            script = ToolScript(_call("search_library", query="golf"), ModelResponse(content=REPLY))
            h = _build(harness, tmp_path, complete=script, lane=_lane(retrieve=retrieve))
            started = time.monotonic()
            answer = h.app.controls().chat("golf?")
            elapsed = time.monotonic() - started
        finally:
            server.close()
        assert answer["ok"] is True, answer
        assert answer["reply"] == REPLY
        tool_results = [m["content"] for m in script.prompts[-1] if m.get("role") == "tool"]
        assert tool_results == [library_tools.COULD_NOT_SEARCH.format(code=code)]
        block = h.app.status()["library"]
        assert block["failures_by_code"] == {code: 1}
        assert block["calls"] == 1
        assert block["calls_ok"] == 0
        assert h.ledger_codes().count(app_module.APP_LIBRARY_DEGRADED) == 1
        assert elapsed < deadline + 1.0, "no turn waits past the client deadline"

    def test_repeats_are_counted_and_recorded_once_until_it_recovers(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        retrieve = FakeRetrieve(library)
        search = _call("search_library", query="golf")
        asks = ("golf?", "golf again?", "golf once more?", "and again?")
        model = ByTurn({ask: search for ask in asks})
        h = _build(harness, tmp_path, complete=model, lane=_lane(library, retrieve))
        retrieve.error = "rag_unavailable"
        h.app.controls().chat("golf?")
        h.app.controls().chat("golf again?")
        assert h.app.status()["library"]["failures_by_code"] == {"rag_unavailable": 2}
        assert h.ledger_codes().count(app_module.APP_LIBRARY_DEGRADED) == 1
        retrieve.error = None
        h.app.controls().chat("golf once more?")
        retrieve.error = "rag_unavailable"
        h.app.controls().chat("and again?")
        assert h.ledger_codes().count(app_module.APP_LIBRARY_DEGRADED) == 2
