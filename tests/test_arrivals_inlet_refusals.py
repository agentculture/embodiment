"""Part of the tests in ``test_arrivals_inlet.py``: refusals and rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from tests import _arrivals_inlet_support as _support
from tests._arrivals_inlet_support import (
    CONV_ID,
    E1,
    EXISTING,
    FINISHED,
    HTTP_STATUS,
    K_ACCEPTED,
    K_CAPPED,
    K_REFUSED,
    K_STALE,
    NOW,
    OUTCOME,
    SOURCE,
    SRC,
    Host,
    Rig,
)

rig = _support.rig


# ── the cap (a relay that floods) ─────────────────────────────────────────────────────


class TestTheCap:
    def test_the_numbers_are_named_constants(self) -> None:
        assert il.MAX_EVENTS_PER_WINDOW == 60
        assert il.MAX_EVENTS_PER_SOURCE_PER_WINDOW == 20
        assert il.CAP_WINDOW_S == pytest.approx(600.0)

    def test_the_total_cap_refuses_the_next_with_a_declared_outcome(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=3, source_cap=3)
        for i in range(3):
            assert rig.send(id=f"e{i}", source=f"s{i}")[OUTCOME] == il.ACCEPTED
        assert rig.send(id="e9", source="s9") == {"ok": True, OUTCOME: il.CAPPED}

    def test_a_capped_event_stores_nothing_and_is_counted(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        rig.send(id="e2")
        assert [a["arrival_id"] for a in rig.store.list()] == [E1]
        assert rig.inlet.status()[K_CAPPED] == 1

    def test_a_capped_event_starts_no_conversation_and_publishes_nothing(
        self, tmp_path: Path
    ) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        rig.send(id="e2")
        assert len(rig.host.opened) == 1
        assert len(rig.host.published) == 1

    def test_one_source_cannot_use_the_whole_total(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=10, source_cap=2)
        rig.send(id="a1")
        rig.send(id="a2")
        assert rig.send(id="a3")[OUTCOME] == il.CAPPED
        assert rig.send(id="b1", source="another")[OUTCOME] == il.ACCEPTED

    def test_the_window_slides(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        assert rig.send(id="e2")[OUTCOME] == il.CAPPED
        rig.clock.advance(il.CAP_WINDOW_S + 1)
        assert rig.send(id="e3")[OUTCOME] == il.ACCEPTED

    def test_a_capped_id_may_be_sent_again_later(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        rig.send()
        rig.send(id="e2")
        rig.clock.advance(il.CAP_WINDOW_S + 1)
        assert rig.send(id="e2")[OUTCOME] == il.ACCEPTED

    def test_a_dropped_stale_event_does_not_use_up_the_cap(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=1, source_cap=1)
        for i in range(5):
            rig.send(id=f"old{i}", time=NOW - st.MAX_EVENT_AGE_S - 10)
        assert rig.send()[OUTCOME] == il.ACCEPTED

    def test_a_flood_keeps_the_store_to_the_cap(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=5, source_cap=5)
        for i in range(200):
            rig.send(id=f"f{i}")
        assert len(rig.store.list()) == 5
        assert rig.inlet.status()[K_CAPPED] == 195

    def test_many_sources_do_not_grow_the_books_without_bound(self, tmp_path: Path) -> None:
        rig = Rig(tmp_path, total_cap=5, source_cap=5)
        for i in range(300):
            rig.send(id=f"f{i}", source=f"s{i}")
            rig.clock.advance(il.CAP_WINDOW_S)
        assert rig.inlet.status()["sources_tracked"] <= 5


# ── a refusal with its declared code ──────────────────────────────────────────────────


class TestRefusals:
    def test_an_event_the_store_calls_invalid_is_a_400(self, rig: Rig) -> None:
        assert rig.send(id="x" * 400) == {
            "ok": False,
            "code": il.INLET_BAD_EVENT_CODE,
            HTTP_STATUS: 400,
        }
        assert rig.inlet.status()[K_REFUSED] == 1

    def test_a_store_that_cannot_save_is_a_503_so_the_relay_retries(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(st.ArrivalStore, "_save", lambda self, arrivals: False)
        assert rig.send() == {
            "ok": False,
            "code": il.INLET_STORE_FAILED_CODE,
            HTTP_STATUS: 503,
        }
        assert rig.inlet.status()[K_REFUSED] == 1
        assert rig.host.recorded[0][0] == il.INLET_STORE_FAILED_CODE
        assert rig.host.published == []

    def test_a_failed_save_is_not_a_duplicate_on_the_retry(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with monkeypatch.context() as broken:
            broken.setattr(st.ArrivalStore, "_save", lambda self, arrivals: False)
            rig.send()
        assert rig.send()[OUTCOME] == il.ACCEPTED

    def test_no_store_is_a_503(self) -> None:
        inlet = il.EventInlet(None, Host().hooks())
        result = inlet.accept({"id": "e", SRC: "s", "type": "t", "text": "x"})
        assert result["ok"] is False
        assert result[HTTP_STATUS] == 503

    def test_a_failure_in_the_host_does_not_lose_the_arrival(self, tmp_path: Path) -> None:
        host = Host(opens=False)
        rig = Rig(tmp_path, host=host)
        assert rig.send()[OUTCOME] == il.ACCEPTED
        assert rig.store.get(E1) is not None
        assert host.recorded[0][0] == il.INLET_CONVERSATION_FAILED_CODE


# ── the conversation (c40) ────────────────────────────────────────────────────────────


class TestTheConversation:
    def test_an_event_that_names_none_starts_a_new_one(self, rig: Rig) -> None:
        rig.send()
        ((conversation, source, kind),) = rig.host.opened
        assert rig.store.get(E1)[CONV_ID] == conversation
        assert source == SOURCE
        assert kind == FINISHED

    def test_the_new_conversation_has_an_id_the_history_can_read(self, rig: Rig) -> None:
        rig.send()
        conversation = rig.store.get(E1)[CONV_ID]
        assert len(conversation) == 32  # the session id's own shape: 16 random bytes in hex
        assert set(conversation) <= set("0123456789abcdef")

    def test_two_events_that_name_none_share_the_default(self, rig: Rig) -> None:
        """Owner decision 2026-12-15: one default conversation, not one per event."""
        rig.send()
        rig.send(id="e2")
        first, second = (rig.store.get(st.relay_key(i))[CONV_ID] for i in ("e1", "e2"))
        assert first == second

    def test_an_event_that_names_one_gwen_has_goes_there(self, rig: Rig) -> None:
        rig.send(conversation=EXISTING)
        assert rig.store.get(E1)[CONV_ID] == EXISTING
        assert rig.host.opened == []

    def test_an_event_that_names_one_gwen_lacks_goes_to_the_default(self, rig: Rig) -> None:
        rig.send(conversation="conv-nobody-has")
        assert rig.store.get(E1)[CONV_ID] != "conv-nobody-has"
        assert len(rig.host.opened) == 1

    def test_the_arrival_is_on_disk_before_the_conversation_is_opened(self, tmp_path: Path) -> None:
        seen: list[Any] = []
        host = Host()
        rig = Rig(tmp_path, host=host)
        original = host.open_conversation

        def look(conversation_id: str, source: str, kind: str) -> bool:
            seen.append(rig.on_disk().get(E1))
            return original(conversation_id, source, kind)

        host.open_conversation = look  # type: ignore[method-assign]
        rig.inlet = il.EventInlet(
            rig.store,
            host.hooks(),
            wall=lambda: rig.clock.wall,
            monotonic=lambda: rig.clock.mono,
        )
        rig.send()
        assert seen[0] is not None

    def test_the_published_event_names_the_conversation(self, rig: Rig) -> None:
        rig.send(conversation=EXISTING)
        ((_, data),) = rig.host.published
        assert data[CONV_ID] == EXISTING


class TestTheRowText:
    def test_it_carries_no_free_text_from_the_event(self) -> None:
        row = il.conversation_row_text("a source\nwith [brackets] and `ticks`", "type; drop table")
        assert "\n" not in row
        assert "[" not in row
        assert "`" not in row
        assert ";" not in row

    def test_it_is_bounded(self) -> None:
        assert len(il.conversation_row_text("s" * 500, "t" * 500)) < 300

    def test_it_says_an_event_arrived(self) -> None:
        assert "event" in il.conversation_row_text("workflow", FINISHED).lower()


class TestStatus:
    def test_every_counter_the_instruction_names_is_there(self, rig: Rig) -> None:
        status = rig.inlet.status()
        for name in (K_ACCEPTED, "duplicate", K_REFUSED, K_STALE, K_CAPPED, "run_known"):
            assert status[name] == 0

    def test_the_cap_is_stated(self, rig: Rig) -> None:
        cap = rig.inlet.status()["cap"]
        assert cap["total"] == il.MAX_EVENTS_PER_WINDOW
        assert cap["per_source"] == il.MAX_EVENTS_PER_SOURCE_PER_WINDOW
        assert cap["window_s"] == pytest.approx(il.CAP_WINDOW_S)
