"""The daemon's library wiring (plan task t13; embodiment#107 t6: no index, no sync).

Covers c11/h7 (citations reach the reply's sources), c31/h18 (the write guard),
c35/h22 (unset = today's behaviour; down = a recorded degradation, chat goes on),
c39 (library tools on typed turns only) and c38 (one source per newspaper issue);
and embodiment#107's c2/h2 (no library index or sync), c6/h4 (a failed retrieve is a
fixed fault, counted and recorded), c8/h6, c25/h18 (the page routes go live) and the
retired index's removal.

Fakes only: a fake GET-only library client (catalog, ``/text``, to-do files), a fake
retrieve over the same synthetic items, the scripted model seam; the real
:class:`RetrieveClient` only against a local fake server or a closed port.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.library.retrieve import RetrieveClient
from tests import _daemon_library_support as _support
from tests._daemon_library_support import (  # noqa: F401
    LIBRARY_TOOLS,
    MEMORY_TOOLS,
    PLANTED,
    PLANTED_DOC,
    PLANTED_FORGET,
    TODO_TOOLS,
    FakeLibrary,
    FakeRetrieve,
    GuardMemory,
    ToolScript,
    _build,
    _call,
    _conversation_lane,
    _item,
    _lane,
    _library,
)
from tests.test_daemon_app import REPLY, SPEECH, _RecordingServer

harness = _support.harness


# ── criterion 1: built only when configured; unset is today ────────────────────


class TestUnsetIsToday:
    def test_no_lane_binds_no_library_tool_and_routes_are_unbound(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript()
        h = _build(harness, tmp_path, complete=script, lane=None)
        answer = h.app.controls().chat("מה עם הלוטרות?")
        assert answer["ok"] is True, answer
        assert script.tool_names[-1] == MEMORY_TOOLS  # no library, no to-do tool (c35, c4)
        controls = h.app.controls()
        assert controls.library_list is None
        assert controls.library_get is None
        assert controls.library_search is None
        assert h.app.status()["library"] == {"configured": False}

    def test_main_without_the_url_builds_no_library(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = _main(tmp_path, monkeypatch)
        try:
            assert application._library is None
            controls = _RecordingServer.captured["controls"]
            assert controls.library_list is None
            assert controls.library_search is None
            assert not (tmp_path / "state" / "library").exists()
        finally:
            application.close(deadline=2.0)

    def test_main_with_the_url_builds_the_lane_and_writes_nothing_for_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = _main(
            tmp_path,
            monkeypatch,
            EMBODIMENT_LIBRARY_URL="http://127.0.0.1:9",
            EMBODIMENT_LIBRARY_KEY="xtk_synthetic_key_value",
        )
        try:
            lane = application._library
            assert lane is not None
            assert isinstance(lane.retrieve, RetrieveClient)
            assert not hasattr(lane, "index")
            assert not hasattr(lane, "sync")
            assert not (tmp_path / "state" / "library").exists(), "no library index is built"
            controls = _RecordingServer.captured["controls"]
            assert controls.library_list is not None
            assert controls.library_get is not None
            assert controls.library_search is not None
            assert application.status()["library"]["configured"] is True
            blob = json.dumps(application.status(), ensure_ascii=False, default=str)
            assert "xtk_synthetic_key_value" not in blob
            assert "xtk_synthetic_key_value" not in repr(lane.retrieve)
            assert "xtk_synthetic_key_value" in application._bus._redact
        finally:
            application.close(deadline=2.0)

    def test_an_unusable_url_is_recorded_and_builds_no_lane(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = _main(tmp_path, monkeypatch, EMBODIMENT_LIBRARY_URL="ftp://library.invalid")
        try:
            assert application._library is None
            codes = [r.code for r in application._state.ledger.read_all()]
            assert app_module.APP_LIBRARY_UNAVAILABLE in codes
        finally:
            application.close(deadline=2.0)


def _main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
    from embodiment.http import access
    from embodiment.library import client as library_client

    monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
    for name in (*access.ACCESS_ENV, library_client.ENV_URL, library_client.ENV_KEY):
        monkeypatch.delenv(name, raising=False)
    for name in (app_module.ENV_RECALL_MODE, app_module.ENV_S2S_ROLE):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)
    return app_module.main()


# ── embodiment#107 t6 criterion 1: no library index, no sync ───────────────────


class TestNoIndexNoSync:
    def test_the_sync_module_is_gone(self) -> None:
        assert importlib.util.find_spec("embodiment.library.sync") is None
        assert not (Path(app_module.__file__).parent.parent / "library" / "sync.py").exists()

    def test_the_daemon_imports_no_sync_and_builds_one_index_for_conversations_only(
        self,
    ) -> None:
        # The daemon app is the facade and the app_* modules split out of it.
        tree = ast.Module(
            body=[
                node
                for path in sorted(Path(app_module.__file__).parent.glob("app*.py"))
                for node in ast.parse(path.read_text(encoding="utf-8")).body
            ],
            type_ignores=[],
        )
        imported = {
            (node.module, alias.name)
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        }
        assert not any("sync" in (module or "") for module, _ in imported)
        assert not any(name == "LibrarySync" for _, name in imported)
        builders = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and any(
                isinstance(call, ast.Call) and getattr(call.func, "id", "") == "DocumentIndex"
                for call in ast.walk(node)
            )
        ]
        assert [b.name for b in builders] == ["_conversation_lane"]
        source = inspect.getsource(app_module.build_library_lane)
        assert "DocumentIndex" not in source
        assert "index" not in source.split('"""')[-1]

    def test_a_typed_search_answers_through_retrieve_with_no_index_anywhere(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        retrieve = FakeRetrieve(library)
        script = ToolScript(_call("search_library", query="hotel"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, lane=_lane(library, retrieve))
        answer = h.app.controls().chat("hotel?")
        assert answer["ok"] is True, answer
        assert retrieve.seen == [{"query": "hotel", "k": 5, "kind": None, "item_ids": None}]
        assert [s["item_id"] for s in answer["sources"] if s["source"] == "library"] == ["13"]
        assert library.fetched == [], "no item file is downloaded for indexing"
        assert not list(tmp_path.rglob("index.json"))

    def test_the_worker_lists_the_catalog_and_never_starts_a_sync(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _library()
        h = _build(harness, tmp_path, library=library, tick=False)
        h.app.start()
        try:
            deadline = time.monotonic() + 5
            while h.app.status()["library"]["catalog_items"] < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            block = h.app.status()["library"]
            assert block["catalog_items"] == 2
            assert block["worker"]["running"] is True
            names = {t.name for t in threading.enumerate()}
            assert not any("sync" in name for name in names), names
            assert library.fetched == []
            assert library.texts == []
        finally:
            report = h.app.close(deadline=2.0)
        assert report.library_stopped is True
        assert "library" not in report.unfinished


class TestTheRetiredIndexIsRemoved:
    """Criterion 4: the first start without the index deletes it, once, recorded."""

    def _plant(self, tmp_path: Path) -> tuple[Path, Path, bytes]:
        state = tmp_path / "state"
        index = state / "library" / "index.json"
        index.parent.mkdir(parents=True)
        index.write_text('{"version": 3, "items": {}}', encoding="utf-8")
        conversations = state / "conversations-index.json"
        body = b'{"synthetic": "conversations index"}'
        conversations.write_bytes(body)
        return index, conversations, body

    def _retired(self, application: Any) -> list[Any]:
        return [
            r
            for r in application._state.ledger.read_all()
            if r.code == app_module.APP_LIBRARY_INDEX_RETIRED
        ]

    def test_first_start_deletes_it_once_and_later_starts_do_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        index, conversations, body = self._plant(tmp_path)
        first = _main(tmp_path, monkeypatch, EMBODIMENT_LIBRARY_URL="http://127.0.0.1:9")
        try:
            assert not index.exists()
            assert conversations.read_bytes() == body
            entries = self._retired(first)
            assert len(entries) == 1
            assert "index.json" in entries[0].detail
        finally:
            first.close(deadline=2.0)
        second = _main(tmp_path, monkeypatch, EMBODIMENT_LIBRARY_URL="http://127.0.0.1:9")
        try:
            assert len(self._retired(second)) == 1, "nothing more on a later start"
            assert conversations.read_bytes() == body
        finally:
            second.close(deadline=2.0)

    def test_it_is_removed_with_the_library_unset_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        index, conversations, body = self._plant(tmp_path)
        application = _main(tmp_path, monkeypatch)
        try:
            assert not index.exists()
            assert conversations.read_bytes() == body
            assert len(self._retired(application)) == 1
        finally:
            application.close(deadline=2.0)

    def test_nothing_there_is_nothing_recorded(self, tmp_path: Path) -> None:
        assert app_module.retire_library_index(tmp_path) is None
        assert app_module.retire_library_index(None) is None
        (tmp_path / "library" / "index.json").mkdir(parents=True)  # not a file: left alone
        assert app_module.retire_library_index(tmp_path) is None
        assert (tmp_path / "library" / "index.json").is_dir()


# ── criterion 2: typed turns only (c39); citations join the sources (c38) ──────


class TestTypedTurnsOnly:
    def test_a_voice_turn_never_sees_a_library_tool_and_a_typed_turn_does(
        self, harness: Any, tmp_path: Path
    ) -> None:
        script = ToolScript()
        h = _build(harness, tmp_path, complete=script)
        h.app.run_turn(SPEECH)
        assert script.tool_names[-1] == MEMORY_TOOLS
        h.app.controls().chat("golf?")
        assert script.tool_names[-1] == MEMORY_TOOLS | LIBRARY_TOOLS | TODO_TOOLS

    def test_a_clip_turn_sees_the_library_tools(self, harness: Any, tmp_path: Path) -> None:
        import io
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(24000)
            handle.writeframes(b"\x00\x00" * 2400)
        script = ToolScript()
        h = _build(harness, tmp_path, complete=script)
        answer = h.app.controls().clip(buf.getvalue(), None)
        assert answer["ok"] is True, answer
        assert script.tool_names[-1] == MEMORY_TOOLS | LIBRARY_TOOLS | TODO_TOOLS

    def test_each_typed_turn_gets_its_own_collector(self, harness: Any, tmp_path: Path) -> None:
        script = ToolScript(_call("search_library", query="alpha"), ModelResponse(content=REPLY))
        h = _build(harness, tmp_path, complete=script, memory=GuardMemory())
        first = h.app.controls().chat("alpha?")
        script.steps = [ModelResponse(content=REPLY)]
        script.tool_names.clear()
        second = h.app.controls().chat("alpha again?")
        assert [s.get("item_id") for s in first["sources"]] == ["9"]
        assert second["sources"] == []
