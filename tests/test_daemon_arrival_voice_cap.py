"""The speech cap, barge-in, the worker's lifecycle and quiet threads."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import store as st
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon import arrival_voice as av
from embodiment.realtime import wire
from tests import _daemon_arrival_voice_support as support
from tests import test_daemon_arrival_turns as base
from tests._daemon_arrival_voice_support import (
    FIRST,
    K_AUDIO,
    K_WORDS,
    LONG,
    MARK,
    _audio,
    _played,
    _Recording,
    _replied,
    _visible_replies,
    _voiced,
    _world,
)
from tests.test_daemon_inlet import send

harness = support.harness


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
