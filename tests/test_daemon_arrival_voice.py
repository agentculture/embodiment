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

import pytest

from embodiment.arrivals import store as st
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon import arrival_turns as at
from embodiment.daemon import arrival_voice as av
from embodiment.realtime import wire
from tests import test_daemon_arrival_turns as base
from tests.test_daemon_inlet import send

harness = base.harness

K_AUDIO = "arrival_audio"
K_TONES = "tones"
K_WORDS = "words"
LONG = "The run you started has finished. The tests pass now. The branch is ready for you."
FIRST = "The run you started has finished."
ITEM = "i1"
MARK = b"\x11\x22" * 8  # the synthesised audio of a sentence, told apart from the tone


def _audio(w: base.World) -> dict[str, Any]:
    return w.app.status()[K_AUDIO]


def _played(w: base.World) -> list[bytes]:
    return list(w.app._ear_endpoint.played)


def _voiced(w: base.World) -> list[str]:
    """What the voice spoke: the sentences it synthesised (see :func:`_world`)."""
    return list(w.synthesised)


def _world(harness: Any, tmp_path: Path, *steps: Any, **kw: Any) -> base.World:
    """A world whose voice records each sentence it synthesises."""
    w = base._world(harness, tmp_path, *steps, **kw)
    w.synthesised = []
    voice = w.app._voice

    def synthesize(sentence: str, config: Any) -> bytes:
        w.synthesised.append(sentence)
        return MARK

    if voice is not None:
        voice._synthesize = synthesize
    return w


def _visible_replies(w: base.World) -> list[str]:
    """Every ``reply`` event the page's transcript would show."""
    return [e.data["text"] for e in w.h.events(base.REPLY)]


def _floor_taken(w: base.World) -> None:
    """The operator starts speaking: the ears thread's own handler (and barge-in)."""
    w.app._on_event(wire.SpeechStarted(item_id=ITEM))


def _floor_free(w: base.World) -> None:
    w.app._on_event(wire.SpeechStopped(item_id=ITEM))


def _replied(w: base.World, level: str = st.NORMAL) -> None:
    """An arrival of *level* and the turn the daemon starts for it, which replies."""
    w.live()
    w.arrive(level=level)
    w.h.clear()
    assert w.tick() == at.REPLIED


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


# ── the level cap in configuration ────────────────────────────────────────────────


class TestTheCap:
    def test_the_default_hears_nothing_and_status_says_how_to_turn_it_on(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = _world(harness, tmp_path, released_defaults=True)
        assert _audio(w)["speaks"] == []
        assert _audio(w)["enabled"] is False
        assert av.ENV_SPEECH_LEVEL in _audio(w)["state"]

    def test_normal_hears_normal_and_urgent(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        assert _audio(w)["speaks"] == [st.NORMAL, st.URGENT]

    def test_urgent_only_holds_back_a_normal_arrival(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        w.app._arrival_voice = av.ArrivalVoice(w.app._arrival_voice._host, level=st.URGENT)
        send(w, level=st.NORMAL)
        _replied(w, level=st.NORMAL)
        w.app._arrival_voice.pump()
        assert av.tone_pcm() not in _played(w)
        assert _voiced(w) == []
        assert _audio(w)[K_WORDS][av.SKIPPED_LEVEL] == 1

    def test_the_daemon_reads_it_from_its_configuration(self, harness: Any, tmp_path: Path) -> None:
        h = harness(
            config=app_module.AppConfig(poll_interval_s=0.01, speech_level=st.URGENT),
            lanes=app_module.AppLanes(
                recall_spawn=base.base._sync_spawn,
                arrivals=st.ArrivalStore(tmp_path / st.ARRIVALS_NAME),
            ),
        )
        assert h.app.status()[K_AUDIO]["speaks"] == [st.URGENT]

    def test_the_environment_sets_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        realtime = app_module.RealtimeConfig()
        monkeypatch.setenv(av.ENV_SPEECH_LEVEL, st.URGENT)
        assert app_module._config_from_env(realtime, None, None).speech_level == st.URGENT
        monkeypatch.delenv(av.ENV_SPEECH_LEVEL)
        unset = app_module._config_from_env(realtime, None, None).speech_level
        assert av.speech_level_cap(unset).name == av.OFF


# ── barge-in: the daemon's own path runs and the words stop (o10; 0.2 s NOT VERIFIED) ──


class TestBargeIn:
    def test_after_a_speech_onset_no_further_sentence_is_spoken_and_barge_in_ran(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """In-memory control flow against a fake endpoint: the onset goes through the ears
        thread's real handler, the endpoint's playback is stopped, and no sentence after the
        first is synthesised. The elapsed-time assertion bounds that control flow only; it is
        not a measurement of real audio stopping."""
        w = _world(harness, tmp_path, None, ModelResponse(content=LONG))
        _replied(w)
        endpoint = w.app._ear_endpoint
        synthesised: list[str] = []
        onset: list[float] = []

        def synthesize(sentence: str, config: Any) -> bytes:
            synthesised.append(sentence)
            if not onset:
                onset.append(time.monotonic())
                w.app._on_event(wire.SpeechStarted(item_id="b1"))  # the ears thread's handler
            return MARK

        w.app._voice._synthesize = synthesize
        stops = endpoint.stopped_playback
        w.app._arrival_voice.pump()
        ended = time.monotonic()
        assert ended - onset[0] < av.BARGE_IN_BOUND_S
        assert synthesised == [FIRST]
        assert MARK not in endpoint.played
        assert endpoint.stopped_playback > stops
        assert _audio(w)[K_WORDS][av.INTERRUPTED] == 1

    def test_the_tone_is_stopped_by_the_same_path(self, harness: Any, tmp_path: Path) -> None:
        w = _world(harness, tmp_path)
        endpoint = w.app._ear_endpoint
        send(w, level=st.URGENT)
        w.app._arrival_voice.pump()
        stops = endpoint.stopped_playback
        w.app._on_event(wire.SpeechStarted(item_id="b2"))
        assert endpoint.stopped_playback == stops + 1


# ── the worker runs with the daemon ───────────────────────────────────────────────


def test_the_worker_starts_and_stops_with_the_arrival_turns(harness: Any, tmp_path: Path) -> None:
    w = _world(harness, tmp_path)
    w.app._start_arrival_turns()
    try:
        send(w, level=st.URGENT)
        deadline = time.monotonic() + 5.0
        while av.tone_pcm() not in _played(w):
            assert time.monotonic() < deadline, "the worker never played the tone"
            time.sleep(0.01)
    finally:
        assert w.app._stop_arrival_turns(2.0) is True


# ── the arrival words keep off the bus only on their own thread (review finding 5) ──


class _Recording:
    def __init__(self, sent: list[str]) -> None:
        self.sent = sent

    def publish(self, kind: str, data: Any = None) -> Any:
        self.sent.append(kind)
        return data


class TestQuietReplies:
    def test_a_reply_on_the_quiet_thread_is_withheld(self) -> None:
        sent: list[str] = []
        bus = av.QuietReplies(_Recording(sent))
        with bus.quiet():
            assert bus.publish("reply", {"text": "x"}) is None
            bus.publish("state", {"component": "voice", "status": "spoken"})
        bus.publish("reply", {"text": "y"})
        assert sent == ["state", "reply"]
        assert bus.withheld == 1

    def test_another_thread_publishes_while_one_is_quiet(self) -> None:
        import threading

        sent: list[str] = []
        bus = av.QuietReplies(_Recording(sent))
        with bus.quiet():
            other = threading.Thread(target=lambda: bus.publish("reply", {"text": "z"}))
            other.start()
            other.join(5.0)
        assert sent == ["reply"]

    def test_with_no_voice_the_words_fail_and_publish_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = _world(harness, tmp_path)
        w.app._voice = None
        w.h.clear()
        with pytest.raises(RuntimeError):
            w.app._speak_unpublished("Hello.")
        assert _visible_replies(w) == []
