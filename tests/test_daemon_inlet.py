"""The event inlet in the daemon (task ``t18`` of the D5 plan).

Spec claims c31/h20, c76/h59, c77/h60, c40 and c82; obligation o1 in full. A relayed event
reaches ``POST /api/inlet/event`` on the inlet's own credential, becomes one arrival on
disk before the route answers, wakes the worker that starts a turn, and that turn is logged
with its own ``via`` and can write nothing. Credentials are built at run time from parts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from embodiment.daemon import arrival_turns as at
from embodiment.daemon import history
from tests import _daemon_inlet_support as support
from tests import test_daemon_arrival_turns as base
from tests._daemon_inlet_support import (
    CONV_ID,
    EVENT,
    IMPERATIVE,
    INSTALL,
    K_INLET,
    K_REFUSED,
    OUTCOME,
    WF_1,
    Wire,
    conversations,
    send,
)

harness = support.harness


# ── bound to the store (c31, h20) ─────────────────────────────────────────────────────


class TestBound:
    def test_the_control_is_bound(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        assert w.app.controls().event_inlet is not None

    def test_an_event_is_one_arrival_on_disk_when_the_control_returns(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        assert send(w) == {"ok": True, OUTCOME: il.ACCEPTED}
        fresh = st.ArrivalStore(tmp_path / "book" / st.ARRIVALS_NAME)
        record = fresh.get(WF_1)
        assert record["origin"] == st.ORIGIN_RELAY
        assert record["text"] == EVENT["text"]

    def test_the_same_id_again_stores_nothing(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w)
        assert send(w)[OUTCOME] == il.DUPLICATE
        assert len(w.store.list()) == 1

    def test_the_arrival_is_published_without_its_text(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        w.h.clear()
        send(w)
        (event,) = w.h.events("arrival")
        assert event.data["id"] == WF_1
        assert event.data["seen"] is False
        assert EVENT["text"] not in json.dumps(event.data)

    def test_the_worker_is_woken(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        w.app._arrival_turns._kick.clear()
        send(w)
        assert w.app._arrival_turns._kick.is_set()

    def test_a_duplicate_does_not_wake_it_again(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w)
        w.app._arrival_turns._kick.clear()
        send(w)
        assert not w.app._arrival_turns._kick.is_set()

    def test_status_counts_the_outcomes(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w)
        send(w)
        send(w, id="old", time=1.0)
        status = w.app.status()[K_INLET]
        assert status["accepted"] == 1
        assert status["duplicate"] == 1
        assert status["stale"] == 1
        for name in (K_REFUSED, "capped", "run_known"):
            assert status[name] == 0

    def test_an_old_event_stores_nothing_and_is_read_from_status(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        assert send(w, time=1.0)[OUTCOME] == il.STALE
        assert w.store.list() == []
        assert w.app.status()[K_INLET]["stale"] == 1

    def test_an_event_about_a_run_in_the_run_book_is_dropped_and_counted(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        book = w.app._runs.book
        w.store._run_known = lambda run_id: book.get(run_id) is not None  # as main() wires it
        book.plan("conv-1", key="k1")
        book.record_submitted("k1", "run_known_1")
        assert send(w, run_id="run_known_1")[OUTCOME] == il.RUN_KNOWN
        assert w.store.list() == []
        assert w.app.status()[K_INLET]["run_known"] == 1

    def test_an_event_about_another_run_is_kept(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        assert send(w, run_id="run_not_hers")[OUTCOME] == il.ACCEPTED

    def test_a_flood_is_capped_and_says_so(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        outcomes = [
            send(w, id=f"f{i}")[OUTCOME] for i in range(il.MAX_EVENTS_PER_SOURCE_PER_WINDOW + 3)
        ]
        assert outcomes.count(il.ACCEPTED) == il.MAX_EVENTS_PER_SOURCE_PER_WINDOW
        assert outcomes[-1] == il.CAPPED
        assert len(w.store.list()) == il.MAX_EVENTS_PER_SOURCE_PER_WINDOW
        assert w.app.status()[K_INLET]["capped"] == 3

    def test_a_save_that_fails_is_a_declared_503(
        self, harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w = base._world(harness, tmp_path)
        monkeypatch.setattr(st.ArrivalStore, "_save", lambda self, arrivals: False)
        assert send(w) == {
            "ok": False,
            "code": il.INLET_STORE_FAILED_CODE,
            "http_status": 503,
        }
        assert il.INLET_STORE_FAILED_CODE in w.h.ledger_codes()


# ── the conversation (c40) ────────────────────────────────────────────────────────────


class TestTheConversation:
    def test_an_event_that_names_none_joins_the_live_conversation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Owner decision, 2026-12-16: the default starts as the conversation he is in."""
        w = base._world(harness, tmp_path)
        live = w.live()
        before = len(conversations(w))
        send(w)
        assert w.store.get(WF_1)[CONV_ID] == live
        assert len(conversations(w)) == before
        assert w.app.status()["inlet"]["default"][CONV_ID] == live

    def test_it_writes_no_row_into_the_live_conversation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        live = w.live()
        rows = len(w.app._history().conversation(live)["turns"])
        send(w)
        assert len(w.app._history().conversation(live)["turns"]) == rows

    def test_with_no_live_conversation_it_starts_a_new_one_the_page_lists(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        assert w.app._session is None
        send(w)
        conversation = w.store.get(WF_1)[CONV_ID]
        assert conversation in [c["id"] for c in conversations(w)]
        assert w.app.status()["inlet"]["default"]["defaults_created"] == 1

    def test_its_first_row_has_the_events_own_via_and_no_operator_words(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, text=IMPERATIVE)
        conversation = w.store.get(WF_1)[CONV_ID]
        (row,) = w.app._history().conversation(conversation)["turns"]
        assert row["role"] == "user"
        assert row["via"] == history.VIA_EVENT
        assert IMPERATIVE not in row["text"]
        assert "workflow.finished" in row["text"]

    def test_an_event_that_names_the_live_conversation_goes_there(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        live = w.live()
        before = len(conversations(w))
        send(w, conversation=live)
        assert w.store.get(WF_1)[CONV_ID] == live
        assert len(conversations(w)) == before

    def test_an_event_that_names_a_conversation_gwen_lacks_starts_a_new_one(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, conversation="nobody-has-this")
        assert w.store.get(WF_1)[CONV_ID] != "nobody-has-this"

    def test_a_dropped_event_starts_no_conversation(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w, time=1.0)
        assert conversations(w) == []

    def test_the_turn_it_starts_replies_in_the_new_conversation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w)
        conversation = w.store.get(WF_1)[CONV_ID]
        w.h.clear()
        assert w.tick() == at.REPLIED
        (reply,) = w.replies()
        assert reply["conversation"] == conversation
        turns = w.app._history().conversation(conversation)["turns"]
        assert [t["role"] for t in turns] == ["user", "assistant"]
        assert turns[-1][at.STARTED_BY_FIELD] == at.STARTED_BY_ARRIVAL
        assert turns[0]["via"] == history.VIA_EVENT

    def test_the_turn_it_starts_has_no_operator_words_and_the_text_inside_the_fence(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, text=IMPERATIVE)
        before = len(w.script.calls)
        w.tick()
        assert w.script.user(before) == at.ARRIVAL_TURN_NOTE
        assert IMPERATIVE not in w.script.user(before)
        assert w.script.system(before).count(IMPERATIVE) == 1

    def test_the_turn_it_continues_in_a_named_conversation_replies_there(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        live = w.live()
        send(w, conversation=live)
        w.h.clear()
        assert w.tick() == at.REPLIED
        assert w.replies()[0]["conversation"] == live

    def test_a_restart_keeps_the_conversation_and_its_first_row(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w)
        conversation = w.store.get(WF_1)[CONV_ID]
        fresh = history.ConversationHistory(Path(w.app._state.dir) / "sessions")
        assert conversation in [c["id"] for c in fresh.conversations()["conversations"]]


class TestTheViaIsItsOwn:
    def test_it_is_not_one_of_the_operators(self) -> None:
        operators = {history.VIA_TYPED, history.VIA_SPOKEN, history.VIA_RECORDED}
        assert history.VIA_EVENT not in operators
        assert history.VIA_EVENT not in {history.VIA_MESH, history.VIA_CLIP}

    def test_the_evidence_says_what_it_is_worth(self) -> None:
        assert history.EVIDENCE[history.VIA_EVENT].startswith("relayed")


__all__ = ["INSTALL", "Wire", "conversations", "send"]
