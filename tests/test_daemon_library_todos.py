"""The daemon's library wiring: the to-do lines and their marks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests import _daemon_library_support as _support
from tests._daemon_library_support import GuardMemory
from tests._daemon_library_support_todo import (
    ID_A1,
    ID_A2,
    ID_B1,
    LIST_A,
    REC_A,
    REC_B,
    _checklist,
    _http_get,
    _todo_h,
    _todo_library,
)

harness = _support.harness


class TestLibraryTodos:
    def test_the_lines_grouped_per_item_in_todays_shape(self, harness: Any, tmp_path: Path) -> None:
        h = _todo_h(harness, tmp_path)
        groups = h.app.controls().todos()
        assert groups == {
            "groups": [
                {
                    "recording_id": REC_B,
                    "title": "2026-10-24 Deck",
                    "date": "2026-10-24",
                    "items": [
                        {
                            "id": ID_B1,
                            "text": "send the deck",
                            "created": "2026-10-24T09:00:00Z",
                            "done": True,
                            "done_at": 1_000.0,
                            "done_by": "operator",
                        }
                    ],
                },
                {
                    "recording_id": REC_A,
                    "title": "2026-10-23 Vet & milk",
                    "date": "2026-10-23",
                    "items": [
                        {
                            "id": ID_A1,
                            "text": "call the vet & book",
                            "created": "2026-10-20T08:00:00Z",
                            "done": False,
                            "done_at": None,
                            "done_by": None,
                        },
                        {
                            "id": ID_A2,
                            "text": "buy milk",
                            "created": "2026-10-20T08:00:00Z",
                            "done": False,
                            "done_at": None,
                            "done_by": None,
                        },
                    ],
                },
            ]
        }
        status, body = _http_get(h.app.controls(), "/api/todos")
        assert (status, body) == (200, groups)

    def test_memory_action_items_no_longer_feed_the_to_dos(
        self, harness: Any, tmp_path: Path
    ) -> None:
        old = {
            "id": "pocket.recA.action.1",
            "type": "action_item",
            "text": "an old memory to-do",
            "metadata": {"source": "pocket", "recording_id": "recA", "title": "t", "date": "d"},
        }
        h = _todo_h(harness, tmp_path, memory=GuardMemory(ingest=[old]))
        ids = [i["id"] for g in h.app.controls().todos()["groups"] for i in g["items"]]
        assert ids == [ID_B1, ID_A1, ID_A2]

    def test_a_mark_publishes_the_checklist_id_and_the_recording_id(
        self, harness: Any, tmp_path: Path
    ) -> None:
        library = _todo_library()
        h = _todo_h(harness, tmp_path, library=library)
        result = h.app.controls().todo_set(ID_A1, True)
        assert result["code"] == ""
        assert result["todo"]["done"] is True
        (event,) = h.events("todo")
        assert event.data["id"] == ID_A1
        assert event.data["recording_id"] == REC_A
        assert (event.data["done"], event.data["by"]) == (True, "operator")
        assert event.data["text"] == "call the vet & book"
        assert (event.data["title"], event.data["date"]) == ("2026-10-23 Vet & milk", "2026-10-23")
        at = event.data["at"]
        items = h.app.controls().todos()["groups"][1]["items"]
        assert (items[0]["done"], items[0]["done_at"], items[0]["done_by"]) == (
            True,
            at,
            "operator",
        )
        block = h.app.status()["todos"]
        assert (block["sent"], block["pending"], block["confirmed"]) == (1, 1, 0)
        assert block["oldest_pending_age_s"] is not None
        # culture-rules flips the line (same id, a new sha256); the next check confirms
        library.replace(
            LIST_A,
            _checklist(
                (ID_A1, "call the vet &amp; book", (at + 1.0, "operator")),
                (ID_A2, "buy milk", None),
            ),
            sha="a2",
        )
        assert h.app._todo_check() is True
        block = h.app.status()["todos"]
        assert (block["sent"], block["pending"], block["confirmed"]) == (1, 0, 1)
        assert block["oldest_pending_age_s"] is None
        shown_at = h.app.controls().todos()["groups"][1]["items"][0]["done_at"]
        assert shown_at == pytest.approx(at + 1.0, abs=1e-5), "the library's stamp now shows"
        assert h.events("todo") == [event], "a confirmed mark is not sent again"

    def test_a_due_mark_is_resent_by_the_check_through_the_same_publish(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _todo_h(harness, tmp_path)
        h.app.controls().todo_set(ID_A2, True)
        assert h.app._todo_check() is True
        assert h.app._todo_check() is True
        first, *again = h.events("todo")
        assert len(again) == 2
        for resend in again:
            assert {k: v for k, v in resend.data.items()} == first.data, "same event, same at"
        block = h.app.status()["todos"]
        assert (block["resends"], block["resends_published"], block["sent"]) == (2, 2, 1)

    def test_a_page_load_confirms_drops_and_counts_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _todo_h(harness, tmp_path)
        h.app.controls().todo_set(ID_A2, True)
        before = h.app.status()["todos"]
        for _ in range(3):
            h.app.controls().todos()
        assert h.app.status()["todos"]["resends"] == before["resends"] == 0
        assert h.events("todo")[1:] == []
