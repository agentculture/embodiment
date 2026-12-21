"""An arrival in the audio, in the daemon (D5 t19).

Spec claim c44 and honesty condition h32, obligation o10: a relayed event or a change of a
run plays a tone through the playback path when the floor is free; the reply of the turn
the daemon starts for it is spoken through the Unprompted seam at a gap inside the
arrival's window; nothing plays while the floor is held or live voice is off; the speech
level cap comes from configuration; after a speech onset no further sentence of the words
is spoken and the daemon's real barge-in path ran (the ears thread's own event handler, with
a fake endpoint). How long real audio takes to stop (o10's 0.2 seconds) is NOT VERIFIED: it
needs a real speaker and microphone on the rig.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from embodiment.arrivals import store as st
from embodiment.contract import ModelResponse
from embodiment.daemon import arrival_turns as at
from embodiment.daemon import arrival_voice as av
from tests import _daemon_arrival_voice_support as support
from tests import test_daemon_arrival_turns as base
from tests._daemon_arrival_voice_support import (
    K_TONES,
    K_WORDS,
    LONG,
    _audio,
    _floor_free,
    _floor_taken,
    _played,
    _replied,
    _visible_replies,
    _voiced,
    _world,
)
from tests.test_daemon_inlet import send

harness = support.harness


# ── the tone ───────────────────────────────────────────────────────────────────────


class TestTheTone:
    def test_a_relayed_event_plays_the_tone_through_the_playback_path(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = _world(harness, tmp_path)
        before = len(_played(w))
        send(w, level=st.NORMAL)
        w.app._arrival_voice.pump()
        assert _played(w)[before:] == [av.tone_pcm()]
        assert _audio(w)[K_TONES][av.PLAYED] == 1

    def test_an_urgent_one_plays_it(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        send(w, level=st.URGENT)
        w.app._arrival_voice.pump()
        assert av.tone_pcm() in _played(w)

    def test_a_quiet_one_plays_nothing(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        send(w, level=st.QUIET)
        w.app._arrival_voice.pump()
        assert av.tone_pcm() not in _played(w)

    def test_nothing_plays_while_the_floor_is_held(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        _floor_taken(w)
        send(w, level=st.URGENT)
        w.app._arrival_voice.pump()
        assert av.tone_pcm() not in _played(w)
        assert _audio(w)[K_TONES][av.SKIPPED_FLOOR_HELD] == 1

    def test_nothing_plays_with_live_voice_off(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        endpoint = w.app._ear_endpoint
        w.app.detach_ear()
        send(w, level=st.URGENT)
        w.app._arrival_voice.pump()
        assert av.tone_pcm() not in endpoint.played
        assert _audio(w)[K_TONES][av.SKIPPED_VOICE_OFF] == 1

    def test_the_route_does_not_wait_for_the_tone(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        send(w, level=st.NORMAL)
        assert av.tone_pcm() not in _played(w)  # the worker plays it, not the route


# ── the words ──────────────────────────────────────────────────────────────────────


class TestTheWords:
    def test_one_spoken_arrival_reply_is_one_visible_reply(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """The reply is published once, marked, by the daemon; speaking it adds no second,
        unmarked copy sentence by sentence (review finding 5)."""
        w = _world(harness, tmp_path, None, ModelResponse(content=LONG))
        _replied(w)
        w.app._arrival_voice.pump()
        assert _audio(w)[K_WORDS][av.SPOKEN] == 1
        assert len(_voiced(w)) == 3
        assert _visible_replies(w) == [LONG]
        marked = w.h.events(base.REPLY)[0].data
        assert marked[at.STARTED_BY_FIELD] == at.STARTED_BY_ARRIVAL

    def test_a_voice_turn_still_publishes_its_own_sentences(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Only the arrival worker's words are kept off the bus: the voice's other replies
        are published as before."""
        w = _world(harness, tmp_path)
        _replied(w)
        w.app._arrival_voice.pump()
        w.h.clear()
        w.app._voice_speak("Hello there.")
        assert _visible_replies(w) == ["Hello there."]

    def test_the_daemon_started_reply_is_spoken_at_a_gap(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = _world(harness, tmp_path)
        _replied(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == [base.SAID]
        assert _audio(w)[K_WORDS][av.SPOKEN] == 1
        assert _audio(w)["unprompted"]["by_source"] == {av.SOURCE: 1}

    def test_they_wait_while_the_floor_is_held(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        _replied(w)
        _floor_taken(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == []
        assert _audio(w)["waiting"] == 1
        _floor_free(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == [base.SAID]

    def test_words_for_an_arrival_seen_before_the_gap_are_dropped(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Review finding 6: the operator saw it while the floor was held; at the gap the
        words are no longer said, and the drop is counted under its own reason."""
        w = _world(harness, tmp_path)
        _replied(w)
        _floor_taken(w)
        w.app._arrival_voice.pump()
        w.store.mark_seen(["run:r1:5"])
        _floor_free(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == []
        assert _audio(w)[K_WORDS][av.ALREADY_SEEN] == 1

    def test_words_for_two_arrivals_are_spoken_while_one_is_unseen(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = _world(harness, tmp_path)
        w.live()
        w.arrive("run:r1:5")
        w.arrive("run:r2:7")
        w.h.clear()
        assert w.tick() == at.REPLIED
        _floor_taken(w)
        w.app._arrival_voice.pump()
        w.store.mark_seen(["run:r1:5"])
        _floor_free(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == [base.SAID]
        assert _audio(w)[K_WORDS][av.SPOKEN] == 1

    def test_past_the_window_they_are_not_spoken(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        _replied(w)
        _floor_taken(w)
        w.app._arrival_voice._wall = lambda: time.time() + av.ARRIVAL_SPEECH_WINDOW_S + 1.0
        _floor_free(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == []
        assert _audio(w)[K_WORDS][av.OUTSIDE_WINDOW] == 1

    def test_the_arrival_stays_in_the_chat_when_unspoken(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = _world(harness, tmp_path)
        conversation = w.live()
        w.arrive(conversation=conversation)
        w.tick()
        _floor_taken(w)
        w.app._arrival_voice._wall = lambda: time.time() + av.ARRIVAL_SPEECH_WINDOW_S + 1.0
        w.app._arrival_voice.pump()
        turns = w.app._history().conversation(conversation)["turns"]
        assert turns[-1]["text"] == base.SAID
        assert w.store.get("run:r1:5") is not None

    def test_live_voice_off_says_nothing(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        w.app.detach_ear()
        _replied(w)
        w.app._arrival_voice.pump()
        assert _voiced(w) == []
        assert _audio(w)[K_WORDS][av.SKIPPED_VOICE_OFF] == 1

    def test_a_quiet_arrival_starts_no_words(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        w.live()
        w.arrive(level=st.QUIET)
        w.h.clear()
        assert w.tick() == at.NOTHING
        w.app._arrival_voice.pump()
        assert _voiced(w) == []
