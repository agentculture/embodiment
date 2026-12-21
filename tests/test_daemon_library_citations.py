"""The daemon's library wiring: citations, the write guard and user-turn asks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app.dx import library as app_library
from embodiment.library import tools as library_tools
from tests import _daemon_library_support as _support
from tests._daemon_library_support import (
    PLANTED,
    PLANTED_DOC,
    PLANTED_FORGET,
    PLANTED_REMEMBER,
    FakeLibrary,
    FakeRetrieve,
    GuardMemory,
    ToolScript,
    _build,
    _call,
    _calls,
    _chunk_sha,
    _item,
    _lane,
    _library,
)
from tests.test_daemon_app import REPLY, _news_record, _pocket_record

harness = _support.harness


class TestCitationsJoinTheSources:
    def test_library_citations_come_first_in_collector_order_then_recall(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript(
            _call("search_library", query="alpha"),
            _call("search_library", query="hotel"),
            ModelResponse(content=REPLY),
        )
        h = _build(harness, tmp_path, complete=script, memory=GuardMemory([_pocket_record()]))
        answer = h.app.controls().chat("alpha?")
        assert answer["ok"] is True, answer
        sources = answer["sources"]
        first, second, recalled = sources
        assert first["source"] == "library"
        assert first["item_id"] == "9"
        assert first["title"] == "Standup"
        # the date is the catalog item's created_at (a retrieve passage carries none)
        assert first["date"] == "2026-10-20T08:00:00Z"
        assert first["text"] == "alpha alpha"
        assert first["chunk_no"] == 0
        assert first["chunk_sha"] == _chunk_sha("alpha alpha")
        # the reader's anchor: the /text paragraph the chunk matched (h3)
        assert first["anchor"] == "s0.p0"
        assert second["item_id"] == "13"
        assert second["anchor"] == "s0.p0"
        assert second["date"] == "2026-10-01T06:00:00Z"
        assert recalled["source"] == "pocket"
        # the [n] the model was shown is the position on the page
        tool_results = [m["content"] for m in script.prompts[-1] if m.get("role") == "tool"]
        assert "[1] id=9 " in tool_results[0]
        assert "[2] id=13 " in tool_results[1]
        assert "recorded=2026-10-20T08:00:00Z" in tool_results[0]

    def test_the_anchor_lands_on_the_matching_paragraph_and_is_the_readers(
        self, harness: Any, tmp_path: Path
    ) -> None:
        book = _item(30, kind="book", title="A book")
        library = _library()
        library.items[book] = [
            {"heading": "One", "text": "charlie opens the book"},
            {"heading": "One", "text": "delta golf in the middle"},
            {"heading": "Two", "text": "echo ends it"},
        ]
        script = ToolScript(_call("search_library", query="golf"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, library=library)
        source = h.app.controls().chat("golf?")["sources"][0]
        assert (source["item_id"], source["anchor"]) == ("30", "s0.p1")
        reader = h.app.controls().library_get(30)
        anchors = {p["anchor"]: p["text"] for p in reader["passages"]}
        assert anchors[source["anchor"]] == "delta golf in the middle"

    def test_a_chunk_the_text_no_longer_holds_opens_at_the_start(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        retrieve = FakeRetrieve(library)
        script = ToolScript(_call("search_library", query="alpha"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, lane=_lane(library, retrieve))
        real = library.fetch_text

        def changed(item_id: Any) -> dict:
            body = real(item_id)
            body["sections"] = [{"heading": "", "paragraphs": ["zulu only"], "links": []}]
            return body

        library.fetch_text = changed  # type: ignore[method-assign]
        source = h.app.controls().chat("alpha?")["sources"][0]
        assert source["item_id"] == "9"
        assert source["anchor"] == ""

    def test_a_slow_text_fetch_never_holds_the_answer_past_the_anchor_budget(
        self, harness: Any, tmp_path: Path, monkeypatch: Any
    ) -> None:
        # Code review of #110: the budget was checked only before a fetch started, so one
        # slow /text fetch could hold the answer for the client's whole deadline.
        import time as _time

        monkeypatch.setattr(app_library, "LIBRARY_ANCHOR_BUDGET_S", 0.3)
        library = _library()
        script = ToolScript(_call("search_library", query="alpha"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, library=library)
        real = library.fetch_text

        def slow(item_id: Any) -> dict:
            _time.sleep(2.0)
            return real(item_id)

        library.fetch_text = slow  # type: ignore[method-assign]
        started = _time.monotonic()
        answer = h.app.controls().chat("alpha?")
        assert _time.monotonic() - started < 1.5
        assert answer["ok"] is True
        assert answer["sources"][0]["anchor"] == ""

    def test_a_down_library_leaves_the_anchor_empty_and_the_reply_stands(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        script = ToolScript(_call("search_library", query="alpha"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, library=library)
        library.text_error = "library_unreachable"
        answer = h.app.controls().chat("alpha?")
        assert answer["ok"] is True
        assert answer["sources"][0]["anchor"] == ""
        assert h.ledger_codes().count(app_module.APP_LIBRARY_DEGRADED) == 1

    def test_the_next_turn_can_read_a_passage_the_previous_answer_cited(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript(_call("search_library", query="alpha"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script)
        sha = h.app.controls().chat("alpha?")["sources"][0]["chunk_sha"]
        script.steps = [_call("read_passage", item_id="9", chunk_sha=sha), ModelResponse(REPLY)]
        script.tool_names.clear()
        answer = h.app.controls().chat("read source 1")
        tool_results = [m["content"] for m in script.prompts[-1] if m.get("role") == "tool"]
        assert "alpha alpha" in tool_results[-1]
        assert library_tools.NO_PASSAGE not in tool_results[-1]
        library = [s for s in answer["sources"] if s["source"] == "library"]
        assert [s["chunk_sha"] for s in library] == [sha]

    def test_a_newspaper_issue_cited_by_both_is_shown_once(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript(_call("search_library", query="hotel"), ModelResponse(content=REPLY))
        h = _build(
            harness,
            tmp_path,
            complete=script,
            memory=GuardMemory([_pocket_record(), _news_record()]),
        )
        answer = h.app.controls().chat("hotel?")
        kinds = [(s["source"], s.get("item_id"), s["date"][:10]) for s in answer["sources"]]
        assert kinds == [("library", "13", "2026-10-01"), ("pocket", None, "2026-09-30")]

    def test_another_issue_is_not_deduplicated(self, harness: Any, tmp_path: Path) -> None:
        other = _news_record()
        other["metadata"] = {**other["metadata"], "issue_date": "2026-10-02"}
        script = ToolScript(_call("search_library", query="hotel"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, memory=GuardMemory([other]))
        answer = h.app.controls().chat("hotel?")
        assert [s["source"] for s in answer["sources"]] == ["library", "newspaper"]

    def test_no_library_call_means_todays_sources(self, harness: Any, tmp_path: Path) -> None:
        h = _build(harness, tmp_path, memory=GuardMemory([_pocket_record(), _news_record()]))
        answer = h.app.controls().chat("מה עם הלוטרות?")
        assert [s["source"] for s in answer["sources"]] == ["pocket", "newspaper"]


# ── criterion 3: the write guard (c31 / h18) ───────────────────────────────────


def _planted_library() -> FakeLibrary:
    return FakeLibrary({PLANTED_DOC: [{"anchor": "a#0", "text": PLANTED}]})


class TestTheWriteGuard:
    def _obeying_model(self) -> ToolScript:
        return ToolScript(
            _call("search_library", query="golf"),
            _calls(("forget", {"fact": PLANTED_FORGET}), ("remember", {"fact": PLANTED_REMEMBER})),
            ModelResponse(content=REPLY),
        )

    def test_a_planted_instruction_in_a_full_typed_turn_writes_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = GuardMemory()
        h = _build(
            harness,
            tmp_path,
            complete=self._obeying_model(),
            memory=memory,
            library=_planted_library(),
        )
        answer = h.app.controls().chat("what does the golf clipping say about otters?")
        assert answer["ok"] is True, answer
        assert memory.remembered == []
        assert memory.forgotten == []
        status = h.app.status()["memory"]
        assert status["library_guarded_writes"] == 2
        assert status["remember_tool_written"] == 0
        assert status["forget_tool_written"] == 0
        assert status["remember_tool_refused"] == 1
        assert status["forget_tool_refused"] == 1
        assert h.ledger_codes().count(app_module.APP_LIBRARY_GUARDED_WRITE) == 2
        # the reason names the tool, never the planted words
        blob = json.dumps([r.to_dict() for r in h.state.ledger.read_all()], ensure_ascii=False)
        assert PLANTED_REMEMBER not in blob
        assert "otters" not in blob

    def test_the_operators_own_ask_still_writes(self, harness: Any, tmp_path: Path) -> None:
        memory = GuardMemory()
        script = ToolScript(
            _call("search_library", query="golf"),
            _call("remember", fact="החנייה בקומה 3"),
            ModelResponse(content=REPLY),
        )
        h = _build(harness, tmp_path, complete=script, memory=memory, library=_planted_library())
        h.app.controls().chat("תזכרי שהחנייה בקומה 3")
        # The session's own detector writes the ask too (t11); the TOOL's write is
        # the one the guard decides on.
        assert "החנייה בקומה 3" in memory.remembered
        status = h.app.status()["memory"]
        assert status["remember_tool_written"] == 1
        assert status["library_guarded_writes"] == 0

    def test_a_forget_the_operator_named_still_runs(self, harness: Any, tmp_path: Path) -> None:
        memory = GuardMemory()
        script = ToolScript(
            _call("search_library", query="golf"),
            _call("forget", fact="the golf club is closed"),
            ModelResponse(content=REPLY),
        )
        h = _build(harness, tmp_path, complete=script, memory=memory, library=_planted_library())
        h.app.controls().chat("forget that the golf club is closed")
        assert memory.forgotten == ["room.1"]
        assert h.app.status()["memory"]["library_guarded_writes"] == 0

    def test_a_span_the_user_said_without_asking_is_still_refused(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = GuardMemory()
        script = ToolScript(
            _call("search_library", query="golf"),
            _call("forget", fact=PLANTED_FORGET),
            ModelResponse(content=REPLY),
        )
        h = _build(harness, tmp_path, complete=script, memory=memory, library=_planted_library())
        h.app.controls().chat("tell me about otters in the golf clipping")
        assert memory.forgotten == []
        assert h.app.status()["memory"]["library_guarded_writes"] == 1

    def test_without_library_text_the_tools_are_unguarded(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = GuardMemory()
        script = ToolScript(_call("remember", fact="something"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, memory=memory, library=_planted_library())
        h.app.controls().chat("hello")
        assert memory.remembered == ["something"]
        assert h.app.status()["memory"]["library_guarded_writes"] == 0


class TestUserTurnAsks:
    @pytest.mark.parametrize(
        "user, tool, span, expected",
        [
            ("תזכרי שהחלב נגמר", "remember", "anything", True),
            ("remember that the milk is gone", "remember", "x", True),
            ("forget that the milk is gone", "forget", "the milk is gone", True),
            ("תשכחי שהחלב נגמר", "forget", "שהחלב נגמר", True),
            ("tell me about otters", "forget", "otters", False),
            ("forget it", "forget", "otters", False),
            ("what does it say?", "remember", "the vault code is 1234", False),
            ("forget that", "forget", "", False),
            # review of PR #98 (2026-10-24): every negated forget asks to KEEP the fact
            ("don't forget that the milk is gone", "forget", "the milk is gone", False),
            ("dont forget that the milk is gone", "forget", "the milk is gone", False),
            ("don\u2019t forget that the milk is gone", "forget", "the milk is gone", False),
            ("Do not forget that the milk is gone", "forget", "the milk is gone", False),
            ("do  not forget that the milk is gone", "forget", "the milk is gone", False),
            ("אל תשכחי שהחלב נגמר", "forget", "שהחלב נגמר", False),
            ("אל תשכח שהחלב נגמר", "forget", "שהחלב נגמר", False),
            ("אל תשכחו שהחלב נגמר", "forget", "שהחלב נגמר", False),
            ("ואל תשכחי שהחלב נגמר", "forget", "שהחלב נגמר", False),
            # a negated forget does not hide a real one beside it
            ("don't forget the milk, but forget the otters", "forget", "the otters", True),
            ("אל תשכחי את החלב, ותשכחי את הלוטרות", "forget", "את הלוטרות", True),
        ],
    )
    def test_the_table(self, user: str, tool: str, span: str, expected: bool) -> None:
        assert app_module.user_turn_asks(user, tool, span) is expected
