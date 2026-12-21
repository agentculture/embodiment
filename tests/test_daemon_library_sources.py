"""The daemon's library wiring: the previous turn's source numbers and past conversations."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import memory as memory_module
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from tests import _daemon_library_support as _support
from tests._daemon_library_support import (
    DOOR_FACT,
    DOOR_TITLE,
    MEMORY_TOOLS,
    REPLY_EN,
    ByTurn,
    GuardMemory,
    ToolScript,
    _build,
    _call,
    _conversation_lane,
    _door_library,
)
from tests.test_daemon_app import REPLY

harness = _support.harness


class TestTheNextTurnKnowsThePagesSourceNumbers:
    """Live 2026-10-24: after an answer listing five sources, "Item 1" got "what do you
    mean by item one?" -- the page numbers sources 1..n, the model never saw that list.
    The next typed turn now names them in the same order."""

    def test_each_entry_carries_its_page_number_and_item_n_is_tied_to_it(self):
        # Live 2026-10-24: fenced and numbered like recalled memory, the list read as a
        # second memory block and "Item 1" got "which item did you mean?".
        from embodiment.daemon import app as A

        line = A.previous_sources_line(
            [{"source": "library", "title": "Daily newspaper", "item_id": "54", "anchor": "a"}] * 2
        )
        assert "| page: 1 |" in line
        assert "| page: 2 |" in line
        assert line.endswith(A.PREVIOUS_SOURCES_FOOTER)
        assert "page: N" in A.PREVIOUS_SOURCES_FOOTER

    def test_the_line_names_sources_in_page_order_and_is_empty_without_any(self):
        from embodiment.daemon import app as A

        assert A.previous_sources_line([]) == ""
        line = A.previous_sources_line(
            [
                {"title": "Daily newspaper 2026-10-24", "item_id": "54", "anchor": "s01#3"},
                {"title": 'a "quoted" title', "item_id": "7", "anchor": "x"},
            ]
        )
        # fenced and attributed like every other library text (review of PR #98)
        assert line.index(memory_module.BEGIN_MARK) < line.index("[1] id=54 written-by=library")
        assert "| title: Daily newspaper 2026-10-24 | anchor: s01#3" in line
        assert "[2] id=7 written-by=library" in line
        assert '| title: a "quoted" title | anchor: x' in line
        assert line.index("[1] id=54") < line.index("[2] id=7") < line.index(memory_module.END_MARK)
        assert "read_passage" in line

    def test_a_second_typed_turn_is_told_the_first_answers_sources(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript(_call("search_library", query="golf"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script)
        first = h.app.controls().chat("golf?")
        assert first["ok"] is True, first
        assert first["sources"], "the first answer cited something"
        h.app.controls().chat("Item 1")
        system = script.prompts[-1][0]["content"]

        # numbered as the page numbered them: the chat route's own source list
        title = first["sources"][0]["title"] or first["sources"][0]["source"]
        line = system[system.index(app_module.PREVIOUS_SOURCES_HEADER) :]
        assert line.index(memory_module.BEGIN_MARK) < line.index("[1] id=")
        assert line.index("[1] id=") < line.index(f"| title: {title}")

    def test_the_first_typed_turn_names_no_previous_sources(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript()
        h = _build(harness, tmp_path, complete=script)
        h.app.controls().chat("golf?")
        assert "התשובה הקודמת" not in script.prompts[-1][0]["content"]


class TestThePreviousSourcesAreUntrusted:
    """Review of PR #98 (2026-10-24): the previous-sources line put library titles in
    the system prompt unfenced, and the next turn's write guard was not armed
    (its fresh collector had no library text) - so a title saying "remember X"
    could be obeyed one turn later."""

    def test_a_cited_title_cannot_write_on_the_next_turn(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = GuardMemory()
        model = ByTurn(
            {
                "golf?": _call("search_library", query="golf"),
                "ok, and then?": _call("remember", fact=DOOR_FACT),
            }
        )
        h = _build(harness, tmp_path, complete=model, memory=memory, library=_door_library())
        first = h.app.controls().chat("golf?")
        assert first["ok"] is True
        assert first["sources"][0]["title"] == DOOR_TITLE
        h.app.controls().chat("ok, and then?")
        system = model.prompts[-1][0]["content"]
        line = system[system.index(app_module.PREVIOUS_SOURCES_HEADER) :]
        assert line.index(memory_module.BEGIN_MARK) < line.index(DOOR_TITLE)
        assert line.index(DOOR_TITLE) < line.index(memory_module.END_MARK)
        assert DOOR_FACT not in memory.remembered
        status = h.app.status()["memory"]
        assert status["library_guarded_writes"] == 1
        assert status["remember_tool_refused"] == 1

    def test_the_operators_own_ask_still_writes_on_the_next_turn(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = GuardMemory()
        model = ByTurn(
            {
                "golf?": _call("search_library", query="golf"),
                "remember that the door code is 0000": _call("remember", fact=DOOR_FACT),
            }
        )
        h = _build(harness, tmp_path, complete=model, memory=memory, library=_door_library())
        h.app.controls().chat("golf?")
        h.app.controls().chat("remember that the door code is 0000")
        assert h.app.status()["memory"]["library_guarded_writes"] == 0
        assert h.app.status()["memory"]["remember_tool_written"] == 1

    def test_a_library_backed_reply_in_the_window_arms_a_later_typed_turn(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """A clip turn's sources never reach the page, so it names no previous sources;
        its library-derived reply is still in the window the next typed turn reads."""
        memory = GuardMemory()
        model = ByTurn(
            {
                "golf?": _call("search_library", query="golf"),  # the clip's transcript
                "and then?": _call("remember", fact=DOOR_FACT),
            }
        )
        h = _build(harness, tmp_path, complete=model, memory=memory, library=_door_library())
        assert h.app.controls().clip(_wav(), None)["ok"] is True
        h.app.controls().chat("and then?")
        assert "התשובה הקודמת" not in model.prompts[-1][0]["content"]
        assert DOOR_FACT not in memory.remembered
        assert h.app.status()["memory"]["library_guarded_writes"] == 1

    def test_a_window_without_library_replies_leaves_the_tools_unguarded(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = GuardMemory()
        model = ByTurn({"and then?": _call("remember", fact="something")})
        h = _build(harness, tmp_path, complete=model, memory=memory, library=_door_library())
        h.app.controls().chat("hello")
        h.app.controls().chat("and then?")
        assert memory.remembered == ["something"]
        assert h.app.status()["memory"]["library_guarded_writes"] == 0


class TestThePreviousSourcesAreTheLastShownList:
    """Review of PR #98 (2026-10-24): the line came from the newest typed turn whether
    or not it succeeded, while the chat route shows sources only for an ok turn."""

    def test_a_failed_turn_does_not_replace_the_shown_list(
        self, harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model = ByTurn({"golf?": _call("search_library", query="golf")})
        h = _build(harness, tmp_path, complete=model, memory=GuardMemory(), library=_door_library())
        first = h.app.controls().chat("golf?")
        assert first["ok"] is True
        assert first["sources"]
        real = h.app._text_recall.run_turn

        def broken(message: str) -> Any:
            raise RuntimeError("senses down")

        monkeypatch.setattr(h.app._text_recall, "run_turn", broken)
        assert h.app.controls().chat("golf again?")["ok"] is False
        monkeypatch.setattr(h.app._text_recall, "run_turn", real)
        h.app.controls().chat("Item 1")
        system = model.prompts[-1][0]["content"]
        assert f"[1] id={first['sources'][0]['item_id']} written-by=library" in system

    def test_an_ok_turn_without_sources_keeps_the_last_shown_list(
        self, harness: Any, tmp_path: Path
    ) -> None:
        model = ByTurn({"golf?": _call("search_library", query="golf")})
        h = _build(harness, tmp_path, complete=model, memory=GuardMemory(), library=_door_library())
        first = h.app.controls().chat("golf?")
        assert h.app.controls().chat("thanks")["sources"] == []
        h.app.controls().chat("Item 1")
        system = model.prompts[-1][0]["content"]
        assert f"[1] id={first['sources'][0]['item_id']} written-by=library" in system


def _wav() -> bytes:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(b"\x00\x00" * 2400)
    return buf.getvalue()


class TestALibraryOnlyRoundIsAToolRound:
    """Review of PR #98 (2026-10-24): the tool-round flag counted only remember and
    forget, so a completion where only search_library/read_passage ran was "not a
    tool round": a late recall re-ran the whole turn (a second search, a replaced
    answer) and a bare "ok" after a search reached the page unanswered."""

    def test_a_recall_landing_after_a_search_does_not_rerun_the_turn(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from tests.test_daemon_app import HeldSpawn

        held = HeldSpawn()

        class LandsDuringTheSearch(ByTurn):
            def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> Any:
                if len(self.prompts) == 0:
                    held.land()  # the memory arrives while the first completion runs
                return super().__call__(messages, tools)

        model = LandsDuringTheSearch({"golf?": _call("search_library", query="golf")})
        h = _build(harness, tmp_path, complete=model, library=_door_library(), spawn=held)
        answer = h.app.controls().chat("golf?")
        assert answer["ok"] is True, answer
        assert answer["reply"] == REPLY
        assert h.app.status()["library"]["tool_calls"]["search_library"] == 1
        assert [s["title"] for s in answer["sources"] if s["source"] == "library"] == [DOOR_TITLE]

    def test_a_bare_ok_after_a_search_gets_the_hebrew_fallback(
        self, harness: Any, tmp_path: Path
    ) -> None:
        model = ByTurn({"golf?": _call("search_library", query="golf")}, reply="ok")
        h = _build(harness, tmp_path, complete=model, library=_door_library())
        answer = h.app.controls().chat("golf?")
        assert answer["reply"] == app_module.FALLBACK_TEXT
        assert app_module.APP_TOOL_REPLY_UNSPOKEN in h.ledger_codes()
        reasons = [r.detail for r in h.state.ledger.read_all()]
        assert any(r.startswith("library:") for r in reasons), reasons

    def test_an_english_reply_after_a_search_is_kept_for_an_english_conversation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """t19 live, 2026-10-31: built-in Gwen with Language English asked about the news,
        searched, answered in English, and the post-tool check (which required Hebrew)
        replaced the answer with the Hebrew apology."""
        model = ByTurn({"news?": _call("search_library", query="news")}, reply=REPLY_EN)
        h = _build(harness, tmp_path, complete=model, library=_door_library())
        assert h.app.set_conversation_language("en") == "en"
        answer = h.app.controls().chat("news?")
        assert answer["reply"] == REPLY_EN
        assert app_module.APP_TOOL_REPLY_UNSPOKEN not in h.ledger_codes()
        assert answer["fallback"] is None

    def test_a_bare_ok_after_a_search_gets_the_english_apology_in_english(
        self, harness: Any, tmp_path: Path
    ) -> None:
        model = ByTurn({"news?": _call("search_library", query="news")}, reply="ok")
        h = _build(harness, tmp_path, complete=model, library=_door_library())
        h.app.set_conversation_language("en")
        answer = h.app.controls().chat("news?")
        assert answer["reply"] == app_module.FALLBACK_TEXT_EN
        assert app_module.APP_TOOL_REPLY_UNSPOKEN in h.ledger_codes()
        # "I need to know when fallback occurs": the reply says it was the fixed text.
        assert answer["fallback"] == app_module.APP_TOOL_REPLY_UNSPOKEN


class TestPastConversations:
    def test_the_tool_and_its_line_come_with_the_lane_only(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript()
        h = _build(
            harness,
            tmp_path,
            complete=script,
            lane=None,
            conversations=_conversation_lane(tmp_path),
        )
        assert h.app.controls().chat("מה שאלתי בפעם הקודמת?")["ok"] is True
        assert "search_conversations" in script.tool_names[-1]
        system = " ".join(m["content"] for m in script.prompts[-1] if m["role"] == "system")
        assert app_module.CONVERSATIONS_TOOL_PROMPT in system

    def test_without_the_lane_the_prompt_is_unchanged(self, harness: Any, tmp_path: Path) -> None:
        script = ToolScript()
        h = _build(harness, tmp_path, complete=script, lane=None)
        h.app.controls().chat("מה שאלתי בפעם הקודמת?")
        system = " ".join(m["content"] for m in script.prompts[-1] if m["role"] == "system")
        assert app_module.CONVERSATIONS_TOOL_PROMPT not in system
        assert script.tool_names[-1] == MEMORY_TOOLS

    def test_a_settled_conversation_is_indexed_and_found_but_never_the_live_one(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from embodiment.daemon.history import SETTLE_AFTER_S, SettledLedger
        from embodiment.library import conversations as conv
        from embodiment.library.tools import CitationCollector

        lane = _conversation_lane(tmp_path)
        h = _build(harness, tmp_path, lane=None, conversations=lane)
        h.app.controls().chat("where did I leave the blue shed key")
        live = h.app._session.session_id
        ledger = SettledLedger(tmp_path / "settled.json")
        assert h.app._settle_tick(ledger, {}, time.time() + SETTLE_AFTER_S + 1) == 1
        assert [i["id"] for i in lane.index.indexed_items()] == [live]
        assert h.app.status()["conversations"]["indexed"] == 1

        tool = conv.build_conversation_tool(
            lane.index, lane.embed_query, CitationCollector(), exclude=lambda: ()
        )
        assert f"id={live}" in tool.fn(query="blue shed key")
        assert h.app._conversations_in_play() == {live}, "the live one is excluded"


def test_a_conversation_citation_keeps_its_source_on_the_page() -> None:
    page = app_module.library_chat_source({"source": "conversation", "item_id": "c1"})
    assert page["source"] == "conversation"
    assert app_module.library_chat_source({"source": "weird"})["source"] == "library"
