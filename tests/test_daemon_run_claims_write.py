"""Where the correction is written, which reply it names, and the turns it never checks."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import turn as turn_module
from embodiment.contract import ModelResponse
from embodiment.daemon import history as history_module
from embodiment.daemon.app.dx import seams as app_seams
from embodiment.http import server as http_server
from tests import _daemon_run_claims_support as support
from tests._daemon_run_claims_support import (
    CLAIM,
    HEBREW,
    HEBREW_LATE,
    LATER,
    LATER_ASK,
    REPLY,
    TYPED,
    ByReply,
    C,
    _assistant_rows,
    _built,
    _correction,
    _corrections,
    _drain,
    _says,
)

harness = support.harness


class TestTheWrite:
    def test_a_held_conversation_gives_way_when_the_daemon_stops(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        conversation = str(h.app._session.session_id)
        held = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with h.app._conversation:
                held.set()
                release.wait(5.0)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(2.0)
        h.app._stopping = True
        started = time.monotonic()
        try:
            assert h.app._run_claim_write(_correction(conversation)) is None
            assert time.monotonic() - started < 1.0
        finally:
            h.app._stopping = False
            release.set()
            holder.join(2.0)

    def test_the_wait_outlasts_the_chat_routes_bound_on_a_typed_turn(self) -> None:
        assert C.WRITE_WAIT_S > http_server.DEFAULT_CHAT_TIMEOUT_S

    def test_a_turn_that_holds_the_conversation_for_40_seconds_still_gets_the_row(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Seen live (2026-12-15): the next turn took 38 s and the correction was not kept."""
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        conversation = str(h.app._session.session_id)
        held = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with h.app._conversation:
                held.set()
                release.wait(5.0)

        me = threading.get_ident()
        real = h.app._clock
        mine: list[float] = []

        def clock() -> float:
            """This thread's clock: 0, then 40 s later, when the holding turn ends."""
            if threading.get_ident() != me:
                return real()
            mine.append(0.0 if not mine else 40.0)
            if len(mine) > 1:
                release.set()
            return mine[-1]

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(2.0)
        h.app._clock = clock
        try:
            written = h.app._run_claim_write(_correction(conversation))
        finally:
            h.app._clock = real
            release.set()
            holder.join(2.0)
        assert written == HEBREW_LATE  # "ref-1" is not the last reply's reference

    def test_an_unknown_conversation_is_not_written(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path)
        assert h.app._run_claim_write(_correction("no-such-conversation")) is None


class TestTheCorrectionNamesItsReply:
    def test_on_time_it_follows_its_reply_with_its_reference(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        answer = h.app.controls().chat(TYPED)
        ref = answer[history_module.TURN_REF_FIELD]
        assert isinstance(ref, str)
        assert len(ref) >= 16
        _drain(h)
        (event,) = _corrections(h)
        assert event[C.CORRECTS_FIELD] == ref
        reply, fix = _assistant_rows(h)[-2:]
        assert reply[history_module.TURN_REF_FIELD] == ref
        assert fix[history_module.CORRECTS_FIELD] == ref
        assert fix["text"] == HEBREW
        assert fix[history_module.TURN_REF_FIELD] is None

    def test_two_typed_turns_before_the_decision(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), _says(LATER), decider=ByReply())
        first = h.app.controls().chat(TYPED)
        second = h.app.controls().chat(LATER_ASK)
        assert first[history_module.TURN_REF_FIELD] != second[history_module.TURN_REF_FIELD]
        _drain(h)
        (event,) = _corrections(h)
        assert event[C.CORRECTS_FIELD] == first[history_module.TURN_REF_FIELD]
        assert event["text"] == HEBREW_LATE  # it cannot be read as correcting the later reply
        rows = _assistant_rows(h)
        assert [r["text"] for r in rows] == [CLAIM, LATER, HEBREW_LATE]
        assert rows[2][history_module.CORRECTS_FIELD] == rows[0][history_module.TURN_REF_FIELD]
        assert rows[1][history_module.TURN_REF_FIELD] == second[history_module.TURN_REF_FIELD]
        assert not any(r[history_module.CORRECTS_FIELD] == rows[1]["turn_ref"] for r in rows)
        window = h.app._session.messages()
        assert window[-1]["content"] == HEBREW_LATE  # the model's window: named, not "just now"

    def test_two_spoken_turns_before_the_decision(self, harness: Any, tmp_path: Path) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), _says(LATER), decider=ByReply())
        h.app.run_turn(TYPED)
        h.app.run_turn(LATER_ASK)
        heard = [e.data for e in h.events("transcript") if e.data.get("role") == "user"]
        refs = [d[history_module.TURN_REF_FIELD] for d in heard]
        assert len(set(refs)) == 2
        _drain(h)
        (event,) = _corrections(h)
        assert event[C.CORRECTS_FIELD] == refs[0]
        assert event["text"] == HEBREW_LATE
        rows = _assistant_rows(h)
        assert [r[history_module.TURN_REF_FIELD] for r in rows[:2]] == refs
        assert rows[2][history_module.CORRECTS_FIELD] == refs[0]

    def test_the_typed_reply_event_carries_its_reference(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM), on=False)
        answer = h.app.controls().chat(TYPED)
        (event,) = [e.data for e in h.events(REPLY)]
        assert event[history_module.TURN_REF_FIELD] == answer[history_module.TURN_REF_FIELD]


# ── no check for a reply nobody heard or one the model did not write (review finding 5) ──


class TestNotChecked:
    def test_a_spoken_reply_superseded_before_it_was_voiced(
        self, harness: Any, tmp_path: Path
    ) -> None:
        def barged(_messages: Any) -> ModelResponse:
            h.app._barge_in()  # the operator speaks again while the reply is being written
            return _says(CLAIM)

        h = _built(harness, tmp_path, barged)
        h.app.run_turn(TYPED)
        assert h.app.status()["turns"]["superseded"] == 1
        assert h.app._run_claims.waiting() == 0
        _drain(h)
        assert h.decider.claim_requests() == []

    @pytest.mark.parametrize("typed", [False, True])
    def test_a_failed_turns_fallback(
        self, harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: bool
    ) -> None:
        def exploding(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("the turn itself fell over")

        h = _built(harness, tmp_path)
        monkeypatch.setattr(app_seams, "run_one_turn", exploding)
        if typed:
            h.app.controls().chat(TYPED)
        else:
            assert h.app.run_turn(TYPED).spoken == turn_module.FALLBACK_TEXT
        assert h.app._run_claims.waiting() == 0
        _drain(h)
        assert h.decider.claim_requests() == []
