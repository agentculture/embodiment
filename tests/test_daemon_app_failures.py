"""Injected failures degrade and keep running; the ears loop."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from embodiment.audio.endpoint import NullEndpoint
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support import Harness, make_complete, silent_pcm
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEars, FakeEndpoint, _FakePopen

harness = _support.harness


# ── criterion 3: every injected failure degrades and keeps running ────────────


class TestInjectedFailures:
    """Five injected faults. Each: one ledger record, one bus event, a live daemon."""

    def _assert_degraded_and_alive(self, h: Harness, code: str, *, timeout: float = 15.0) -> None:
        """Both facts, and the daemon still answering. Eventually, not atomically.

        The daemon appends to the crash ledger BEFORE it publishes the
        ``degradation`` event, deliberately (the ledger is the record that
        must survive a kill; see ``DaemonApp._record``). So a poll that stops
        the moment the ledger record appears can drain the bus before the
        publish has run — measured on ``realtime/t15`` at ``28a4b46``:
        4 of 25 runs of the dead-gateway test failed exactly there, with
        ``app-ears-unavailable not published: []``. Waiting for both facts is
        the assertion the criterion actually makes; asserting them
        simultaneously was asserting an ordering the code does not promise.
        """
        deadline = time.monotonic() + timeout
        while True:
            in_ledger = code in h.ledger_codes()
            published = [e.data["code"] for e in h.events("degradation")]
            if in_ledger and code in published:
                break
            assert (
                time.monotonic() < deadline
            ), f"{code}: in_ledger={in_ledger} published={published}"
            time.sleep(0.02)
        assert isinstance(h.app.status(), dict)

    def test_a_dead_gateway_degrades_and_the_daemon_keeps_running(self, harness: Any) -> None:
        h = harness(ears=FakeEars(connect_ok=False))
        h.app.start()
        self._assert_degraded_and_alive(h, app_module.APP_EARS_UNAVAILABLE)
        assert h.app.run_turn(SPEECH).spoken == REPLY

    def test_an_stt_error_degrades_and_the_next_turn_still_runs(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.ears.emit(wire.ServerError(code="stt_failed", message="whisper fell over"))
        self._assert_degraded_and_alive(h, app_module.APP_STT_ERROR)
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert "whisper fell over" not in json.dumps(
            [r.to_dict() for r in h.state.ledger.read_all()]
        )

    def test_a_tts_error_degrades_and_the_next_turn_still_runs(self, harness: Any) -> None:
        def exploding_synth(sentence: str, config: Any) -> bytes:
            raise RuntimeError("tts is down")

        h = harness(synthesize=exploding_synth)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        self._assert_degraded_and_alive(h, "voice-tts-failed")
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert h.app.status()["turns"]["completed"] == 2

    def test_no_device_degrades_and_the_daemon_still_speaks_into_the_void(
        self, harness: Any
    ) -> None:
        def no_device() -> Any:
            raise RuntimeError("PortAudio is not installed")

        h = harness(endpoints=no_device)
        h.app.start()
        self._assert_degraded_and_alive(h, app_module.APP_NO_ENDPOINT)
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert [e.data["text"] for e in h.events("reply")] == [REPLY]
        assert h.app.status()["ear"]["active"] is not None

    def test_no_backend_leaves_a_HOST_ear_that_is_degraded_and_recoverable(
        self, harness: Any
    ) -> None:
        """The case a host actually meets: no audio backend on PATH.

        t7 round 4 replaced the sounddevice import with subprocess audio, so
        "no device" is now "no pipewire or alsa on PATH". The real
        :class:`HostEndpoint` still degrades at ``attach`` rather than
        raising, so the ear is ``host`` and *deaf*, never ``null`` — and a
        later stop/start builds a fresh endpoint that re-probes PATH, which
        is the recovery a NullEndpoint could not offer.
        """
        from embodiment.audio.host import DEGRADED_NO_BACKEND, HostEndpoint

        def no_backend() -> Any:
            return HostEndpoint(which=lambda name: None)

        h = harness(endpoints=no_backend)
        h.app.start()
        status = h.app.status()
        assert status["ear"]["active"] == "host"
        assert status["ear"]["kind"] == "HostEndpoint"
        assert status["ear"]["degraded"] is True
        self._assert_degraded_and_alive(h, DEGRADED_NO_BACKEND)
        assert app_module.APP_NO_ENDPOINT not in h.ledger_codes()
        assert h.app.run_turn(SPEECH).spoken == REPLY

    def test_a_stop_then_start_re_probes_for_a_backend_that_appeared(self, harness: Any) -> None:
        """The recovery the degraded host ear exists for, driven as a host would."""
        from embodiment.audio.host import HostEndpoint

        present = {"path": False}

        def probing() -> Any:
            return HostEndpoint(
                which=lambda name: "/usr/bin/pw-record" if present["path"] else None,
                popen=_FakePopen,
            )

        h = harness(endpoints=probing)
        h.app.start()
        assert h.app.status()["ear"]["degraded"] is True

        present["path"] = True  # the operator installs pipewire
        controls = h.app.controls()
        controls.stop_voice()
        controls.start_voice()
        assert h.app.status()["ear"]["active"] == "host"
        assert h.app.status()["ear"]["degraded"] is False

    def test_a_box_without_proc_asound_cards_degrades_rather_than_raising(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """A container with no ``/proc/asound/cards`` must not take the daemon down."""
        from embodiment.audio.host import HostEndpoint

        missing = tmp_path / "no-such-cards"

        def without_cards() -> Any:
            return HostEndpoint(
                device="usb",
                which=lambda name: f"/usr/bin/{name}",
                cards_path=missing,
                popen=_FakePopen,
            )

        h = harness(endpoints=without_cards)
        h.app.start()
        assert h.app.status()["ear"]["active"] == "host"
        assert isinstance(h.app.status(), dict)
        assert h.app.run_turn(SPEECH).spoken == REPLY

    def test_a_backend_that_cannot_be_spawned_degrades(self, harness: Any) -> None:
        from embodiment.audio.host import DEGRADED_OPEN, HostEndpoint

        def refusing_popen(*args: Any, **kwargs: Any) -> Any:
            raise OSError(2, "No such file or directory")

        def cannot_spawn() -> Any:
            return HostEndpoint(which=lambda name: f"/usr/bin/{name}", popen=refusing_popen)

        h = harness(endpoints=cannot_spawn)
        h.app.start()
        self._assert_degraded_and_alive(h, DEGRADED_OPEN)
        assert h.app.status()["ear"]["active"] == "host"
        assert h.app.run_turn(SPEECH).spoken == REPLY

    def test_a_factory_that_fails_leaves_a_NULL_ear_instead(self, harness: Any) -> None:
        """The other route: nothing to recover, so the stand-in is named as such."""

        def no_factory() -> Any:
            raise RuntimeError("PortAudio is not installed")

        h = harness(endpoints=no_factory)
        h.app.start()
        status = h.app.status()
        assert status["ear"]["active"] == "null"
        assert status["ear"]["kind"] == "NullEndpoint"
        assert status["ear"]["degraded"] is True
        assert app_module.APP_NO_ENDPOINT in h.ledger_codes()

    def test_a_recall_timeout_degrades_and_the_turn_continues(self, harness: Any) -> None:
        def slow_recall(query: str, **kwargs: Any) -> Any:
            time.sleep(1.0)
            return SimpleNamespace(ok=True, records=[], degradation=None)

        h = harness(
            recall_fn=slow_recall,
            config=AppConfig(recall_deadline=0.05, poll_interval_s=0.01),
        )
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert result.spoken == REPLY
        self._assert_degraded_and_alive(h, "recall-deadline-exceeded")
        assert h.app.status()["recall"]["mode"] is None

    def test_the_recall_mode_actually_in_effect_is_reported(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        assert h.app.status()["recall"]["mode"] == "lexical"
        assert h.app.status()["recall"]["semantic"] is False

    def test_an_endpoint_that_attaches_degraded_says_so(self, harness: Any) -> None:
        """An ear with no driver behind it still attaches — and must not look healthy."""
        h = harness()
        h.app.attach_ear("host", NullEndpoint())
        self._assert_degraded_and_alive(h, "endpoint-null")

    def test_a_model_seam_that_raises_still_speaks_a_fallback(self, harness: Any) -> None:
        h = harness(complete=make_complete(fail=True))
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert result.spoken
        assert any(code.startswith("turn-") for code in h.ledger_codes())
        assert h.app.run_turn(SPEECH).spoken


# ── the ears loop, the turn queue and shutdown ────────────────────────────────


class TestEarsLoop:
    def test_a_transcription_drives_one_turn_end_to_end(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        h.ears.emit(wire.TranscriptionCompleted(text=SPEECH, item_id="i1"))
        deadline = time.monotonic() + 15.0
        while h.app.status()["turns"]["completed"] < 1:
            assert time.monotonic() < deadline, "no turn ran"
            time.sleep(0.02)
        assert [e.data["text"] for e in h.events("reply")] == [REPLY]

    def test_speech_started_during_playback_is_the_barge_in(self, harness: Any) -> None:
        endpoint = FakeEndpoint()
        h = harness(endpoints=lambda: endpoint)
        h.app.start()
        endpoint._playing = True
        h.ears.emit(wire.SpeechStarted(item_id="i1"))
        deadline = time.monotonic() + 15.0
        while endpoint.stopped_playback == 0:
            assert time.monotonic() < deadline, "playback was never stopped"
            time.sleep(0.02)

    def test_a_captured_frame_reaches_the_ears_and_the_bus(self, harness: Any) -> None:
        endpoint = FakeEndpoint()
        h = harness(endpoints=lambda: endpoint)
        h.app.start()
        endpoint.on_frame(silent_pcm(2))
        assert len(h.ears.sent) == 1
        features = [e for e in h.events("features") if e.data["direction"] == "in"]
        assert len(features) == 2

    def test_played_audio_is_traced_out_to_the_bus(self, harness: Any) -> None:
        h = harness(synthesize=lambda sentence, config: silent_pcm(4))
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        deadline = time.monotonic() + 15.0
        while True:
            h.app.pump()
            out = [e for e in h.events("features") if e.data["direction"] == "out"]
            if out:
                break
            assert time.monotonic() < deadline, "played audio was never traced"
            time.sleep(0.02)

    def test_the_transcript_text_is_verbatim(self, harness: Any) -> None:
        hostile = "  שלום\u202e  \u200fgwen  "
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(hostile)
        assert [e.data["text"] for e in h.events("transcript")] == [hostile]
