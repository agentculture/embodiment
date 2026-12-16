"""An arrival in the audio, over fakes (D5 t19).

Spec claim c44 and honesty condition h32 (culture-agents
``docs/specs/2026-12-12-d5-embodiment-integration.md``), obligation o10: a tone when an
arrival of a level that speaks comes and the floor is free; Gwen's words wait for a gap
inside the arrival's window and are dropped after it; nothing plays while the floor is
held or live voice is off; a speech level cap in configuration decides which levels speak;
barge-in stops the words.
"""

from __future__ import annotations

import struct
import threading
import time
from typing import Any, Optional

import pytest

from embodiment.arrivals.store import NORMAL, QUIET, URGENT
from embodiment.audio.endpoint import SAMPLE_RATE_HZ
from embodiment.daemon import arrival_voice as av
from embodiment.daemon.recall_events import DROP_ALREADY_SPOKEN

RECEIVED = 1_000.0
WORDS = "A run you started has finished. The tests pass now."
FIRST = "A run you started has finished."
K_TONES = "tones"
K_WORDS = "words"
K_WAITING = "waiting"


class Room:
    """The daemon as the arrival audio sees it: a playback path, a voice, the floor."""

    def __init__(self) -> None:
        self.now = RECEIVED
        self.live_on = True
        self.held = False
        self.busy_now = False
        self.play_ok = True
        self.played: list[bytes] = []
        self.said: list[str] = []
        self.records: list[tuple[str, str]] = []
        self.on_speak: Optional[Any] = None

    def play(self, pcm: bytes) -> bool:
        self.played.append(pcm)
        return self.play_ok

    def speak(self, sentence: str) -> None:
        self.said.append(sentence)
        if self.on_speak is not None:
            self.on_speak(sentence)

    def host(self) -> av.AudioHost:
        return av.AudioHost(
            play=self.play,
            speak=self.speak,
            live=lambda: self.live_on,
            floor_held=lambda: self.held,
            busy=lambda: self.busy_now,
            record=lambda code, reason: self.records.append((code, reason)),
        )


def _voice(room: Room, level: str = NORMAL, **kw: Any) -> av.ArrivalVoice:
    return av.ArrivalVoice(room.host(), level=level, wall=lambda: room.now, **kw)


def _arrival(arrival_id: str = "a1", level: str = NORMAL, received: float = RECEIVED) -> dict:
    return {"arrival_id": arrival_id, "level": level, "received_at": received}


def _event(arrival_id: str = "a1", level: str = NORMAL, seen: bool = False) -> dict:
    return {"id": arrival_id, "level": level, "seen": seen, "at": RECEIVED}


# ── the level cap (configuration) ──────────────────────────────────────────────────


class TestTheLevelCap:
    def test_unset_is_off_and_hears_nothing(self) -> None:
        for value in (None, "", " ", "off", " OFF "):
            cap = av.speech_level_cap(value)
            assert cap.levels == frozenset()
            assert cap.name == av.OFF
            assert cap.valid is True

    def test_the_default_is_off(self) -> None:
        assert av.DEFAULT_SPEECH_LEVEL == av.OFF

    def test_normal_speaks_normal_and_urgent(self) -> None:
        assert av.speech_level_cap(" Normal ").levels == frozenset({NORMAL, URGENT})

    def test_urgent_speaks_urgent_only(self) -> None:
        assert av.speech_level_cap("urgent").levels == frozenset({URGENT})

    def test_quiet_never_speaks_whatever_the_setting(self) -> None:
        for value in (None, "", NORMAL, URGENT, QUIET, "loud"):
            assert QUIET not in av.speech_level_cap(value).levels

    def test_an_unknown_value_never_widens_what_is_heard_and_says_so(self) -> None:
        cap = av.speech_level_cap("loud")
        assert cap.levels == frozenset()
        assert cap.name == av.OFF
        assert cap.valid is False

    def test_quiet_as_a_setting_is_unknown(self) -> None:
        assert av.speech_level_cap(QUIET).valid is False

    def test_status_shows_the_cap_and_its_setting(self) -> None:
        status = _voice(Room(), level=URGENT).status()
        assert status["level_cap"] == URGENT
        assert status["speaks"] == [URGENT]
        assert status["setting"] == av.ENV_SPEECH_LEVEL
        assert status["cap_valid"] is True
        assert status["enabled"] is True

    def test_status_says_plainly_that_it_is_off_and_which_setting_turns_it_on(self) -> None:
        status = _voice(Room(), level="").status()
        assert status["enabled"] is False
        assert status["level_cap"] == av.OFF
        assert status["speaks"] == []
        assert status["state"].startswith("off")
        assert av.ENV_SPEECH_LEVEL in status["state"]

    def test_off_plays_no_tone_and_speaks_no_words(self) -> None:
        room = Room()
        voice = _voice(room, level="")
        assert voice.arrived(_event(level=URGENT)) is False
        assert voice.say([_arrival(level=URGENT)], WORDS) == av.SKIPPED_LEVEL
        voice.pump()
        assert room.played == []
        assert room.said == []


# ── the tone ───────────────────────────────────────────────────────────────────────


class TestTheTone:
    def test_a_normal_arrival_with_the_floor_free_plays_one_tone(self) -> None:
        room = Room()
        voice = _voice(room)
        assert voice.arrived(_event()) is True
        voice.pump()
        assert room.played == [av.tone_pcm()]
        assert voice.status()[K_TONES][av.PLAYED] == 1

    def test_an_urgent_arrival_plays_it(self) -> None:
        room = Room()
        voice = _voice(room)
        voice.arrived(_event(level=URGENT))
        voice.pump()
        assert len(room.played) == 1

    def test_a_quiet_arrival_plays_nothing(self) -> None:
        room = Room()
        voice = _voice(room)
        assert voice.arrived(_event(level=QUIET)) is False
        voice.pump()
        assert room.played == []
        assert voice.status()[K_TONES][av.SKIPPED_LEVEL] == 1

    def test_the_cap_holds_back_a_normal_one(self) -> None:
        room = Room()
        voice = _voice(room, level=URGENT)
        voice.arrived(_event(level=NORMAL))
        voice.pump()
        assert room.played == []

    def test_nothing_plays_while_the_floor_is_held(self) -> None:
        room = Room()
        room.held = True
        voice = _voice(room)
        voice.arrived(_event())
        voice.pump()
        room.held = False
        voice.pump()
        assert room.played == []
        assert voice.status()[K_TONES][av.SKIPPED_FLOOR_HELD] == 1

    def test_nothing_plays_while_gwen_speaks(self) -> None:
        room = Room()
        room.busy_now = True
        voice = _voice(room)
        voice.arrived(_event())
        voice.pump()
        assert room.played == []
        assert voice.status()[K_TONES][av.SKIPPED_BUSY] == 1

    def test_nothing_plays_with_live_voice_off(self) -> None:
        room = Room()
        room.live_on = False
        voice = _voice(room)
        voice.arrived(_event())
        voice.pump()
        assert room.played == []
        assert voice.status()[K_TONES][av.SKIPPED_VOICE_OFF] == 1

    def test_a_seen_mark_is_not_an_arrival(self) -> None:
        room = Room()
        voice = _voice(room)
        assert voice.arrived(_event(seen=True)) is False
        voice.pump()
        assert room.played == []

    def test_arrivals_together_share_one_tone(self) -> None:
        room = Room()
        voice = _voice(room)
        voice.arrived(_event("a1"))
        voice.arrived(_event("a2"))
        voice.pump()
        assert len(room.played) == 1
        assert voice.status()[K_TONES][av.MERGED] == 1

    def test_a_failed_play_is_counted(self) -> None:
        room = Room()
        room.play_ok = False
        voice = _voice(room)
        voice.arrived(_event())
        voice.pump()
        assert voice.status()[K_TONES][av.FAILED] == 1

    def test_a_malformed_event_plays_nothing(self) -> None:
        room = Room()
        voice = _voice(room)
        assert voice.arrived("not an event") is False  # type: ignore[arg-type]
        voice.pump()
        assert room.played == []

    def test_the_tone_is_short_raw_samples_at_the_playback_rate(self) -> None:
        pcm = av.tone_pcm()
        samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
        assert len(samples) == int(SAMPLE_RATE_HZ * av.TONE_S)
        assert max(abs(s) for s in samples) > 0
        assert abs(samples[0]) < 100  # faded in: no click
        assert abs(samples[-1]) < 100  # faded out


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
