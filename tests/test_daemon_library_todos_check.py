"""The daemon's library wiring: the to-do check, the worker, faults and Gwen's tools."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from tests import _daemon_library_support as _support
from tests._daemon_library_support import TODO_TOOLS, ToolScript, _build, _call, _item
from tests._daemon_library_support_todo import (
    ID_A1,
    ID_A2,
    ID_B1,
    LIST_A,
    LIST_B,
    REC_A,
    REC_B,
    _checklist,
    _http_get,
    _todo_h,
    _todo_library,
)
from tests.test_daemon_app import REPLY

harness = _support.harness


class TestLibraryTodos:
    def test_the_check_never_runs_during_a_live_turn(self, harness: Any, tmp_path: Path) -> None:
        library = _todo_library()
        h = _todo_h(harness, tmp_path, library=library)
        gets = library.gets
        with h.app._lock:
            h.app._turns_in_flight += 1
        try:
            assert h.app._todo_check() is False
            due = app_module._LibraryDue(todo=0.0, catalog=1e9)
            wait = h.app._library_step(due, lambda: 100.0)
            assert wait == pytest.approx(app_module.LIBRARY_CATCH_UP_S)
        finally:
            with h.app._lock:
                h.app._turns_in_flight -= 1
        assert library.gets == gets, "a live turn held: nothing was read"
        assert h.app.status()["todos"]["checks_deferred"] == 2
        assert h.app._todo_check() is True
        assert library.gets > gets

    def test_the_check_touches_only_the_to_do_source(self, harness: Any, tmp_path: Path) -> None:
        library = _todo_library()
        h = _todo_h(harness, tmp_path, library=library)
        library.items[_item(70, title="late transcript")] = [{"anchor": "z#0", "text": "echo"}]
        library.replace(LIST_B, _checklist((ID_B1, "send the deck v2", None)), sha="b2")
        library.listed.clear()
        library.fetched.clear()
        assert h.app._todo_check() is True
        assert library.listed == ["todo"]
        assert library.fetched == ["61"], "only the changed to-do item is re-read"
        assert library.texts == [], "no document is read for a to-do check"
        assert h.app._library.catalog.meta("70") is None, "the catalog keeps its own clock"
        groups = h.app.controls().todos()["groups"]
        assert groups[0]["items"][0]["text"] == "send the deck v2"

    def test_the_worker_runs_the_check_on_its_own_clock(self, harness: Any, tmp_path: Path) -> None:
        library = _todo_library()
        h = _build(harness, tmp_path, library=library, tick=False)
        now = [0.0]
        due = app_module._LibraryDue()
        assert app_module.TODO_CHECK_INTERVAL_S == app_module.TODO_ROUND_TRIP_BOUND_S / 2 == 30.0
        assert h.app._library.todo_interval_s == app_module.TODO_CHECK_INTERVAL_S

        def counts() -> tuple[int, int]:
            return h.app.status()["todos"]["checks"], h.app._library.catalog.listings

        h.app._library_step(due, lambda: now[0])
        assert counts() == (1, 1)
        now[0] = 29.0
        assert h.app._library_step(due, lambda: now[0]) == pytest.approx(1.0)
        assert counts() == (1, 1)
        assert app_module.LIBRARY_CATALOG_INTERVAL_S == 60.0
        for t, expected in ((30.0, (2, 1)), (60.0, (3, 2)), (90.0, (4, 2)), (120.0, (5, 3))):
            now[0] = t
            h.app._library_step(due, lambda: now[0])
            assert counts() == expected, "the to-do check runs beside the catalog listing"

    def test_the_worker_thread_loads_the_to_dos(self, harness: Any, tmp_path: Path) -> None:
        h = _build(harness, tmp_path, library=_todo_library(), tick=False)
        h.app.start()
        try:
            deadline = time.monotonic() + 5
            while not h.app.status()["todos"]["loaded"] and time.monotonic() < deadline:
                time.sleep(0.02)
            assert h.app.status()["todos"]["lines"] == 3
            assert len(h.app.controls().todos()["groups"]) == 2
        finally:
            assert h.app.close(deadline=2.0).library_stopped is True

    def test_a_down_library_answers_a_declared_code_and_is_recorded(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _todo_library()
        h = _todo_h(harness, tmp_path, library=library)
        h.app.controls().todo_set(ID_A1, True)
        library.list_error = "library_unreachable"
        h.app._todo_check()
        h.app._todo_check()
        answer = h.app.controls().todos()
        assert answer == {"groups": [], "code": "library_unavailable"}
        status, body = _http_get(h.app.controls(), "/api/todos")
        assert (status, body["code"], "groups" in body) == (503, "library_unavailable", False)
        assert h.ledger_codes().count(app_module.APP_TODOS_DEGRADED) == 1, "once per transition"
        block = h.app.status()["todos"]
        assert (block["available"], block["code"]) == (False, "library_unreachable")
        assert block["failures_by_code"] == {"library_unreachable": 2}
        assert (block["pending"], block["dropped"]) == (1, 0), "a down library drops no mark"
        library.list_error = None
        h.clear()
        h.app._todo_check()
        assert any(e.data == {"component": "todos", "status": "online"} for e in h.events("state"))
        assert len(h.app.controls().todos()["groups"]) == 2

    def test_never_loaded_is_unavailable_not_empty(self, harness: Any, tmp_path: Path) -> None:
        library = _todo_library()
        library.list_error = "library_timeout"
        h = _build(harness, tmp_path, library=library, tick=False)
        assert h.app.controls().todos()["code"] == "library_unavailable", "before any check"
        h.app._todo_check()
        assert h.app.controls().todos() == {"groups": [], "code": "library_unavailable"}
        assert h.app.controls().todo_set(ID_A1, True)["code"] == "todo-unknown"
        assert h.app.status()["todos"]["loaded"] is False

    def test_an_unreadable_item_is_a_recorded_code_and_keeps_its_last_good_lines(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from embodiment.http import server as s

        assert s.TODOS_UNAVAILABLE_CODE == app_module.TODOS_UNAVAILABLE
        library = _todo_library()
        h = _todo_h(harness, tmp_path, library=library)
        library.replace(LIST_B, b"\xff\xfe not utf-8", sha="b9")
        h.app._todo_check()
        block = h.app.status()["todos"]
        assert (block["code"], block["lines"]) == ("todo_parse_failed", 3)
        assert block["unreadable"] == 1
        # one unreadable item no longer takes the page down (code review of #109): the
        # last good lines are served, and the failure is still recorded
        page = h.app.controls().todos()
        assert "code" not in page or page["code"] is None
        assert sum(len(g["items"]) for g in page["groups"]) == 3
        assert app_module.APP_TODOS_DEGRADED in h.ledger_codes()

    def test_no_library_reports_not_configured(self, harness: Any, tmp_path: Path) -> None:
        h = _build(harness, tmp_path, lane=None)
        assert h.app.controls().todos() == {"groups": [], "code": "library-not-configured"}
        status, body = _http_get(h.app.controls(), "/api/todos")
        assert (status, body["code"]) == (503, "library-not-configured")
        block = h.app.status()["todos"]
        assert (block["configured"], block["available"]) == (False, False)
        assert h.app.controls().todo_set(ID_A1, True)["code"] == "todo-unknown"

    def test_status_todos_carries_every_counter(self, harness: Any, tmp_path: Path) -> None:
        h = _todo_h(harness, tmp_path)
        block = h.app.status()["todos"]
        for key in (
            "items",
            "lines",
            "sent",
            "confirmed",
            "pending",
            "oldest_pending_age_s",
            "resends",
            "dropped",
            "available",
            "code",
            "checks",
            "failures",
            "check_interval_s",
        ):
            assert key in block, key
        assert (block["items"], block["lines"], block["checks"]) == (2, 3, 1)
        json.dumps(block)  # status is JSON

    def test_old_memory_record_marks_are_pruned_at_the_first_load(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _build(harness, tmp_path, library=_todo_library(), tick=False)
        assert h.app._todo_states.set("pocket.recA.action.1", True, "operator") is not None
        h.app._todo_check()
        path = Path(h.app._state.dir) / "todos-done.json"
        assert json.loads(path.read_text()) == {}
        assert h.app.status()["todos"]["dropped"] == 1

    def test_a_line_that_leaves_drops_its_pending_mark_and_a_new_one_shows(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _todo_library()
        h = _todo_h(harness, tmp_path, library=library)
        h.app.controls().todo_set(ID_A2, True)
        new_id = f"pocket.{REC_A}.3"
        library.replace(
            LIST_A, _checklist((ID_A1, "call the vet", None), (new_id, "new line", None)), sha="a3"
        )
        h.app._todo_check()
        ids = [i["id"] for i in h.app.controls().todos()["groups"][1]["items"]]
        assert ids == [ID_A1, new_id]
        block = h.app.status()["todos"]
        assert (block["dropped"], block["pending"]) == (1, 0)
        del library.items[next(i for i in library.items if i.id == 61)]
        h.app._todo_check()
        assert [g["recording_id"] for g in h.app.controls().todos()["groups"]] == [REC_A]


class TestGwenAndTheLibraryTodos:
    def test_list_todos_sees_the_library_lines_fenced(self, harness: Any, tmp_path: Path) -> None:
        script = ToolScript(_call("list_todos", status="open"), ModelResponse(content=REPLY))
        h = _todo_h(harness, tmp_path, complete=script)
        assert h.app.controls().chat("what is left?")["ok"] is True
        assert TODO_TOOLS <= script.tool_names[-1]
        tool_text = " ".join(
            str(m.get("content")) for m in script.prompts[-1] if m.get("role") == "tool"
        )
        assert "buy milk" in tool_text
        assert ID_A2 in tool_text
        assert "send the deck" not in tool_text, "done lines filtered out"
        assert h.app.status()["library"]["tool_calls"]["list_todos"] == 1

    def test_list_todos_before_the_first_load_is_a_fault_not_none(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from embodiment.daemon import todos as todos_module

        script = ToolScript(_call("list_todos"), ModelResponse(content=REPLY))
        library = _todo_library()
        library.list_error = "library_unreachable"
        h = _build(harness, tmp_path, library=library, complete=script, tick=False)
        h.app._todo_check()
        h.app.controls().chat("what is left?")
        tool_text = " ".join(
            str(m.get("content")) for m in script.prompts[-1] if m.get("role") == "tool"
        )
        assert todos_module.NO_TODOS not in tool_text
        assert "list_todos failed" in tool_text

    def test_gwen_marks_one_only_when_the_operator_asks(self, harness: Any, tmp_path: Path) -> None:
        mark = _call("set_todo_done", todo_id=ID_A2, done=True)
        script = ToolScript(mark, ModelResponse(content=REPLY))
        h = _todo_h(harness, tmp_path, complete=script)
        h.app.controls().chat("what's left on my list?")
        assert h.events("todo") == [], "no ask, no mark"
        script.steps = [mark, ModelResponse(content=REPLY)]
        script.tool_names.clear()
        h.app.controls().chat("סמני שקניתי חלב")
        (event,) = h.events("todo")
        assert (event.data["id"], event.data["recording_id"]) == (ID_A2, REC_A)
        assert event.data["by"] == "gwen"
        assert h.app.status()["conversations"]["todos_marked"] == 1

    def test_an_unknown_to_do_is_refused_and_nothing_is_published(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _todo_h(harness, tmp_path)
        assert h.app.controls().todo_set(f"pocket.{REC_B}.9", True) == {
            "todo": None,
            "code": "todo-unknown",
        }
        assert h.app.controls().todo_set("../x", True)["code"] == "todo-bad-request"
        assert h.events("todo") == []
