"""A turn the daemon starts, and how an arrival enters a turn (D5 t17), the module alone.

``ArrivalTurns`` picks the arrivals that may start a turn (normal and urgent, unseen, not yet
read by a completion, inside their age bound), caps the turns it starts, gives way to the
operator and fences every arrival through the one fence, ``memory.render_recalled``. The
daemon's own wiring is tested in ``tests/test_daemon_arrival_turns.py``.
"""

from __future__ import annotations

from typing import Any

from embodiment import memory
from embodiment.arrivals import store as st
from embodiment.daemon import arrival_fence as af
from embodiment.daemon import arrival_turns as at
from tests._arrival_turns_support import (  # noqa: F401  (re-exported for other tests)
    CONV,
    OTHER,
    START,
    TEXT,
    Clock,
    Host,
    _add,
    _store,
    _Turn,
    _turns,
)


class TestWhatStartsATurn:
    def test_an_urgent_arrival_starts_one_turn_with_the_arrival_fenced(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        assert turns.tick(host.host()) == at.REPLIED
        (turn,) = host.turns
        assert turn.conversation == CONV
        assert turn.block.startswith(at.ARRIVAL_NOTE)
        assert memory.BEGIN_MARK in turn.block
        assert f"{memory.QUOTE}{af.ORIGIN_RUN_LINE} done (urgent) from run. {TEXT}" in turn.block
        assert host.written == ["the run finished"]
        assert store.get("a1")["entered"] is True
        assert store.get("a1")["seen"] is False

    def test_a_normal_arrival_starts_one_too(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.NORMAL)
        host = Host()
        turns.tick(host.host())
        assert len(host.turns) == 1

    def test_a_quiet_arrival_starts_nothing(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.QUIET)
        host = Host()
        assert turns.tick(host.host()) == at.NOTHING
        assert host.turns == []

    def test_a_seen_arrival_starts_nothing(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        store.mark_seen(["a1"])
        host = Host()
        turns.tick(host.host())
        assert host.turns == []

    def test_an_arrival_past_its_age_starts_nothing(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        turns._wall.t = START + at.ARRIVAL_MAX_AGE_S + 1  # type: ignore[attr-defined]
        host = Host()
        turns.tick(host.host())
        assert host.turns == []

    def test_an_arrival_read_once_starts_nothing_again(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        turns.tick(host.host())
        turns.tick(host.host())
        assert len(host.turns) == 1

    def test_no_store_starts_nothing(self) -> None:
        turns = at.ArrivalTurns(None)
        assert turns.tick(Host().host()) == at.NOTHING
        assert turns.status()["waiting"] == 0

    def test_several_arrivals_of_one_conversation_enter_one_turn_together(
        self, tmp_path: Any
    ) -> None:
        """A restart's catch-up is one completion per conversation, never a burst."""
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        _add(store, "a2", st.NORMAL, text="the deploy failed")
        host = Host()
        turns.tick(host.host())
        (turn,) = host.turns
        assert [a["arrival_id"] for a in turn.arrivals] == ["a1", "a2"]

    def test_one_turn_takes_one_conversation_the_oldest_first(self, tmp_path: Any) -> None:
        """S10: a turn never answers conversation Y's arrivals in conversation X."""
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT, conversation_id=OTHER)
        _add(store, "a2", st.NORMAL)
        host = Host()
        turns.tick(host.host())
        assert host.turns[0].conversation == OTHER
        assert host.turns[0].ids == ("a1",)
        assert store.get("a2")["entered"] is False
        turns.tick(host.host())
        assert host.turns[1].conversation == CONV
        assert host.turns[1].ids == ("a2",)

    def test_a_long_queue_is_served_oldest_first(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        for n in range(at.MAX_ARRIVALS_PER_TURN + 3):
            _add(store, f"a{n:02d}", st.NORMAL)
        host = Host()
        turns.tick(host.host())
        turns.tick(host.host())
        first, second = host.turns
        assert first.ids == tuple(f"a{n:02d}" for n in range(at.MAX_ARRIVALS_PER_TURN))
        assert second.ids == ("a08", "a09", "a10")

    def test_a_conversation_that_cannot_be_found_starts_nothing(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host(session_found=False)
        assert turns.tick(host.host()) == at.FAILED
        assert host.recorded == [at.ARRIVAL_TURN_NO_SESSION]
        assert store.get("a1")["entered"] is False

    def test_no_session_is_recorded_once_per_outage_and_backs_off(self, tmp_path: Any) -> None:
        """S6: not a degradation every second."""
        turns, store, clock = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host(session_found=False)
        for _ in range(5):
            turns.tick(host.host())
        assert host.recorded == [at.ARRIVAL_TURN_NO_SESSION]
        assert host.sessions_asked == 1
        assert turns.status()["failed"] == 1
        clock.t += at.ARRIVAL_TURN_RETRY_S + 1
        turns.tick(host.host())
        assert host.sessions_asked == 2
        assert host.recorded == [at.ARRIVAL_TURN_NO_SESSION]
        host.session_found = True
        clock.t += at.ARRIVAL_TURN_RETRY_S + 1
        assert turns.tick(host.host()) == at.REPLIED


class TestOutcomes:
    def test_a_chosen_silence_writes_nothing_and_reads_the_arrival(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        host.silence = "nothing worth saying"
        assert turns.tick(host.host()) == at.SILENT
        assert host.written == []
        assert host.silenced == ["nothing worth saying"]
        assert store.get("a1")["entered"] is True
        assert turns.status()["silent"] == 1

    def test_a_superseded_silence_publishes_and_marks_nothing(self, tmp_path: Any) -> None:
        """N12."""
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host(during=turns.operator_turn)
        host.silence = "nothing worth saying"
        assert turns.tick(host.host()) == at.SUPERSEDED
        assert host.silenced == []
        assert store.get("a1")["entered"] is False

    def test_a_silence_that_ends_after_close_publishes_and_marks_nothing(
        self, tmp_path: Any
    ) -> None:
        """N12: the daemon is stopping (busy) when the completion comes back."""
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        host.silence = "nothing worth saying"
        host.during = lambda: setattr(host, "is_busy", True)
        assert turns.tick(host.host()) == at.SUPERSEDED
        assert host.silenced == []
        assert store.get("a1")["entered"] is False

    def test_an_empty_ending_says_nothing_and_the_arrival_stays_unread(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        host.fallback = "turn-empty-completion"
        assert turns.tick(host.host()) == at.EMPTY
        assert host.written == []
        assert store.get("a1")["entered"] is False
        assert store.get("a1")["seen"] is False

    def test_an_arrival_is_tried_a_bounded_number_of_times(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        host.fallback = "turn-empty-completion"
        for _ in range(at.MAX_ARRIVAL_TURN_ATTEMPTS + 2):
            turns.tick(host.host())
        assert len(host.turns) == at.MAX_ARRIVAL_TURN_ATTEMPTS
        assert turns.status()["given_up"] == 1

    def test_a_completion_that_raises_is_empty_and_recorded(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()

        def boom() -> None:
            raise RuntimeError("gateway gone")

        host.during = boom
        assert turns.tick(host.host()) == at.EMPTY
        assert host.recorded == [at.ARRIVAL_TURN_FAILED]

    def test_a_write_that_finds_the_conversation_taken_drops_the_reply(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        host.write_ok = False
        assert turns.tick(host.host()) == at.SUPERSEDED
        assert store.get("a1")["entered"] is False
        assert turns.status()["superseded"] == 1


class TestTheOperatorComesFirst:
    def test_nothing_starts_while_a_turn_holds_the_conversation(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host()
        host.is_busy = True
        assert turns.tick(host.host()) == at.WAITING
        assert host.turns == []
        host.is_busy = False
        assert turns.tick(host.host()) == at.REPLIED

    def test_an_operator_turn_supersedes_a_running_one(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        host = Host(during=lambda: turns.operator_turn())
        assert turns.tick(host.host()) == at.SUPERSEDED
        assert host.written == []
        assert store.get("a1")["entered"] is False

    def test_an_operator_turn_takes_its_conversations_arrivals_once(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.QUIET)
        _add(store, "a2", st.URGENT, conversation_id=OTHER)
        operator = _Turn()
        block = turns.take(operator, CONV)
        assert f"{memory.QUOTE}{af.ORIGIN_RUN_LINE} done (quiet) from run. {TEXT}" in block
        assert "a2" not in turns.taken(operator)
        assert turns.entered(operator, answered=True) == 1
        assert turns.take(_Turn(), CONV) == ""
        assert turns.status()["entered_in_operator_turns"] == 1

    def test_a_later_completion_of_the_same_turn_keeps_the_block(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        operator = _Turn()
        first = turns.take(operator, CONV)
        turns.entered(operator, answered=True)
        assert turns.take(operator, CONV) == first

    def test_an_unanswered_operator_turn_leaves_the_arrival_unread(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        operator = _Turn()
        turns.take(operator, CONV)
        assert turns.entered(operator, answered=False) == 0
        assert store.get("a1")["entered"] is False

    def test_no_conversation_takes_nothing(self, tmp_path: Any) -> None:
        turns, store, _ = _turns(tmp_path)
        _add(store, "a1", st.URGENT)
        assert turns.take(_Turn(), "") == ""
