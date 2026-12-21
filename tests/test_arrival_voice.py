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

from embodiment.arrivals.store import NORMAL, QUIET, URGENT
from embodiment.audio.endpoint import SAMPLE_RATE_HZ
from embodiment.daemon import arrival_voice as av
from tests._arrival_voice_support import (  # noqa: F401  (re-exported for other tests)
    FIRST,
    K_TONES,
    K_WAITING,
    K_WORDS,
    RECEIVED,
    WORDS,
    Room,
    _arrival,
    _event,
    _voice,
)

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
