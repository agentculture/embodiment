"""Part of the tests in ``test_arrival_voice.py``: words and worker."""

from __future__ import annotations

import threading
import time

import pytest

from embodiment.arrivals.store import NORMAL, QUIET, URGENT
from embodiment.daemon import arrival_voice as av
from embodiment.daemon.recall_events import DROP_ALREADY_SPOKEN
from tests._arrival_voice_support import (
    FIRST,
    K_WAITING,
    K_WORDS,
    RECEIVED,
    WORDS,
    Room,
    _arrival,
    _event,
    _voice,
)

# ── the words ──────────────────────────────────────────────────────────────────────


class TestTheWords:
    def test_with_the_floor_free_they_are_spoken_sentence_by_sentence(self) -> None:
        room = Room()
        voice = _voice(room)
        assert voice.say([_arrival()], WORDS) == av.WAITING
        voice.pump()
        assert room.said == [FIRST, "The tests pass now."]
        assert voice.status()[K_WORDS][av.SPOKEN] == 1

    def test_they_wait_for_a_gap_inside_the_window(self) -> None:
        room = Room()
        room.held = True
        voice = _voice(room)
        voice.say([_arrival()], WORDS)
        room.now = RECEIVED + av.ARRIVAL_SPEECH_WINDOW_S - 1.0
        voice.pump()
        assert room.said == []
        assert voice.status()[K_WAITING] == 1
        room.held = False
        voice.pump()
        assert room.said[0] == FIRST

    def test_they_wait_while_gwen_speaks_and_follow_her_reply(self) -> None:
        room = Room()
        room.busy_now = True
        voice = _voice(room)
        voice.say([_arrival()], WORDS)
        voice.pump()
        assert room.said == []
        room.busy_now = False
        voice.pump()
        assert room.said[0] == FIRST

    def test_past_the_window_they_are_dropped(self) -> None:
        room = Room()
        room.held = True
        voice = _voice(room)
        voice.say([_arrival()], WORDS)
        room.now = RECEIVED + av.ARRIVAL_SPEECH_WINDOW_S + 0.5
        room.held = False
        voice.pump()
        assert room.said == []
        assert voice.status()[K_WORDS][av.OUTSIDE_WINDOW] == 1
        assert voice.status()[K_WAITING] == 0

    def test_an_arrival_already_past_its_window_is_not_spoken(self) -> None:
        room = Room()
        voice = _voice(room)
        old = _arrival(received=RECEIVED - av.ARRIVAL_SPEECH_WINDOW_S - 1.0)
        voice.say([old], WORDS)
        voice.pump()
        assert room.said == []

    def test_the_window_is_the_newest_speaking_arrivals(self) -> None:
        room = Room()
        voice = _voice(room)
        old = _arrival("a1", received=RECEIVED - av.ARRIVAL_SPEECH_WINDOW_S - 1.0)
        voice.say([old, _arrival("a2")], WORDS)
        voice.pump()
        assert room.said[0] == FIRST

    def test_a_window_can_be_configured(self) -> None:
        room = Room()
        voice = _voice(room, window_s=5.0)
        room.held = True
        voice.say([_arrival()], WORDS)
        room.now = RECEIVED + 6.0
        room.held = False
        voice.pump()
        assert room.said == []

    def test_live_voice_off_says_nothing(self) -> None:
        room = Room()
        room.live_on = False
        voice = _voice(room)
        assert voice.say([_arrival()], WORDS) == av.SKIPPED_VOICE_OFF
        voice.pump()
        assert room.said == []

    def test_live_voice_turned_off_while_they_wait_drops_them(self) -> None:
        room = Room()
        room.held = True
        voice = _voice(room)
        voice.say([_arrival()], WORDS)
        room.live_on = False
        room.held = False
        voice.pump()
        assert room.said == []
        assert voice.status()[K_WORDS][av.SKIPPED_VOICE_OFF] == 1

    def test_a_level_the_cap_holds_back_says_nothing(self) -> None:
        room = Room()
        voice = _voice(room, level=URGENT)
        assert voice.say([_arrival(level=NORMAL)], WORDS) == av.SKIPPED_LEVEL
        voice.pump()
        assert room.said == []

    def test_a_quiet_arrival_says_nothing(self) -> None:
        room = Room()
        voice = _voice(room)
        assert voice.say([_arrival(level=QUIET)], WORDS) == av.SKIPPED_LEVEL

    def test_the_same_arrivals_are_spoken_once(self) -> None:
        room = Room()
        voice = _voice(room)
        voice.say([_arrival()], WORDS)
        voice.pump()
        voice.say([_arrival()], WORDS)
        voice.pump()
        assert room.said.count(FIRST) == 1
        assert voice.status()[K_WORDS][DROP_ALREADY_SPOKEN] == 1

    def test_waiting_words_are_capped(self) -> None:
        room = Room()
        room.held = True
        voice = _voice(room)
        for index in range(av.MAX_WAITING_WORDS + 1):
            voice.say([_arrival(f"a{index}")], WORDS)
        assert voice.status()[K_WAITING] == av.MAX_WAITING_WORDS
        assert voice.status()[K_WORDS][av.CAPPED] == 1

    def test_empty_words_are_dropped_with_no_fallback(self) -> None:
        room = Room()
        voice = _voice(room)
        voice.say([_arrival()], "   ")
        voice.pump()
        assert room.said == []

    def test_a_floor_taken_between_gate_and_speech_waits_again(self) -> None:
        room = Room()
        calls = {"n": 0}

        def held() -> bool:
            calls["n"] += 1
            return calls["n"] >= 2  # free at the gate, held when Unprompted looks

        voice = av.ArrivalVoice(
            av.AudioHost(
                play=room.play,
                speak=room.speak,
                live=lambda: True,
                floor_held=held,
                busy=lambda: False,
                record=lambda code, reason: None,
            ),
            level=NORMAL,
            wall=lambda: room.now,
        )
        voice.say([_arrival()], WORDS)
        voice.pump()
        assert room.said == []
        assert voice.status()[K_WAITING] == 1


# ── barge-in (o10). The 0.2 s bound for real audio is NOT VERIFIED: no test here plays
# sound; these show the control flow against a fake room. ─────────────────────────────


class TestBargeIn:
    def test_a_barge_in_stops_the_words_at_the_next_sentence(self) -> None:
        room = Room()
        voice = _voice(room)

        def barge(_sentence: str) -> None:
            room.held = True  # speech_started: the floor is taken

        room.on_speak = barge
        voice.say([_arrival()], WORDS)
        voice.pump()
        assert room.said == [FIRST]
        assert voice.status()[K_WORDS][av.INTERRUPTED] == 1

    def test_after_the_floor_is_taken_no_further_sentence_is_spoken(self) -> None:
        """Control flow against a fake room, not audio: once the floor is taken during a
        long utterance, the seam stops before the next sentence and returns promptly (the
        elapsed time is in-memory work, not how long a real speaker takes to go quiet)."""
        room = Room()
        voice = _voice(room)
        taken: list[float] = []

        def barge(_sentence: str) -> None:
            room.held = True
            taken.append(time.monotonic())

        room.on_speak = barge
        voice.say([_arrival()], WORDS * 20)
        voice.pump()
        ended = time.monotonic()
        assert ended - taken[0] < av.BARGE_IN_BOUND_S
        assert len(room.said) == 1


# ── the worker ─────────────────────────────────────────────────────────────────────


class TestTheWorker:
    def test_it_plays_and_speaks_and_stops(self) -> None:
        room = Room()
        voice = _voice(room)
        stop = threading.Event()
        voice.start(stop, poll_s=0.01)
        voice.arrived(_event())
        voice.say([_arrival()], WORDS)
        deadline = time.monotonic() + 5.0
        while len(room.said) < 2:
            assert time.monotonic() < deadline, "the worker never spoke"
            time.sleep(0.01)
        assert voice.stop(stop, 2.0) is True
        assert len(room.played) == 1

    def test_stopping_drops_what_waits(self) -> None:
        room = Room()
        room.held = True
        voice = _voice(room)
        stop = threading.Event()
        voice.start(stop, poll_s=0.01)
        voice.say([_arrival()], WORDS)
        voice.stop(stop, 2.0)
        assert voice.status()[K_WAITING] == 0
        assert voice.status()[K_WORDS][av.CLOSED] == 1

    def test_stop_without_start_is_fine(self) -> None:
        assert _voice(Room()).stop(threading.Event(), 0.1) is True

    def test_a_fault_is_counted_and_recorded_once(self) -> None:
        room = Room()
        voice = _voice(room)

        def boom() -> bool:
            raise RuntimeError("live probe broke")

        voice._host = av.AudioHost(  # a broken seam, as a fault in the worker would be
            play=room.play,
            speak=room.speak,
            live=boom,
            floor_held=lambda: False,
            busy=lambda: False,
            record=room.host().record,
        )
        voice.arrived(_event())
        assert voice.safe_pump() is False
        voice.arrived(_event("a2"))
        voice.safe_pump()
        assert voice.status()["faults"] == 2
        assert [code for code, _ in room.records] == [av.ARRIVAL_AUDIO_FAULT]
        assert voice.safe_pump() is True


@pytest.mark.parametrize("level", [NORMAL, URGENT])
def test_the_chosen_normal_cap_speaks(level: str) -> None:
    assert _voice(Room(), level=NORMAL).speaks(level) is True


@pytest.mark.parametrize("level", [NORMAL, URGENT, QUIET])
def test_the_default_cap_speaks_nothing(level: str) -> None:
    assert _voice(Room(), level="").speaks(level) is False


# ── words for arrivals the operator has seen (review finding 6) ─────────────────────


class TestSeenBeforeTheGap:
    def _room(self, unseen: set[str]) -> tuple[Room, av.ArrivalVoice]:
        room = Room()
        host = room.host()
        voice = av.ArrivalVoice(
            av.AudioHost(
                play=host.play,
                speak=host.speak,
                live=host.live,
                floor_held=host.floor_held,
                busy=host.busy,
                record=host.record,
                unseen=lambda arrival_id: arrival_id in unseen,
            ),
            level=NORMAL,
            wall=lambda: room.now,
        )
        return room, voice

    def test_all_seen_drops_the_words_under_their_reason(self) -> None:
        unseen = {"a1"}
        room, voice = self._room(unseen)
        room.held = True
        voice.say([_arrival("a1")], "It finished.")
        voice.pump()
        unseen.clear()
        room.held = False
        voice.pump()
        assert room.said == []
        assert voice.status()["words"][av.ALREADY_SEEN] == 1

    def test_one_of_two_unseen_still_speaks(self) -> None:
        room, voice = self._room({"a2"})
        voice.say([_arrival("a1"), _arrival("a2")], "Both finished.")
        voice.pump()
        assert room.said == ["Both finished."]

    def test_with_no_seam_every_arrival_counts_as_unseen(self) -> None:
        room = Room()
        voice = _voice(room)
        voice.say([_arrival("a1")], "It finished.")
        voice.pump()
        assert room.said == ["It finished."]
