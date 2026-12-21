"""Voice seams, a silent stop, loopback origins."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.voice import Voice
from tests import _daemon_app_support as _support
from tests._daemon_app_support import _RecordingServer
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEndpoint

harness = _support.harness


class TestVoiceSeams:
    """t12 round 3: one voice, re-pointed; features drained through its own API."""

    def test_a_handover_re_points_the_same_voice_instead_of_rebuilding(
        self, harness: Any, tmp_path: Path
    ) -> None:
        built: list[Voice] = []

        h = harness()
        original_factory = h.app._voice_factory

        def counting_factory(endpoint: Any) -> Voice:
            voice = original_factory(endpoint)
            built.append(voice)
            return voice

        h.app._voice_factory = counting_factory
        h.app.attach_ear("host", FakeEndpoint(name="host"))
        h.app.attach_ear("browser", FakeEndpoint(name="browser"))
        assert len(built) == 1, "the voice was rebuilt for the second ear"
        assert h.app._voice is built[0]

    def test_a_degradation_from_after_the_handover_is_still_recorded(self, harness: Any) -> None:
        """The fold index used to point past a freshly rebuilt voice's empty list."""

        def exploding_synth(sentence: str, config: Any) -> bytes:
            raise RuntimeError("tts is down")

        h = harness(synthesize=exploding_synth)
        h.app.attach_ear("host", FakeEndpoint(name="host"))
        h.app.run_turn(SPEECH)
        assert "voice-tts-failed" in h.ledger_codes()
        h.app.attach_ear("browser", FakeEndpoint(name="browser"))
        h.clear()
        h.app.run_turn(SPEECH)
        published = [e.data["code"] for e in h.events("degradation")]
        assert "voice-tts-failed" in published, published

    def test_attaching_warms_the_playback_link_up(self, harness: Any) -> None:
        """The verdict must exist BEFORE the first reply, not because of it."""
        endpoint = FakeEndpoint()
        h = harness()
        h.app.attach_ear("host", endpoint)

        assert len(endpoint.played) == 1, "no warm-up, or more than one"
        buffer = endpoint.played[0]
        expected = int(app_module.PLAYBACK_RATE_HZ * app_module.WARMUP_SILENCE_S) * 2
        assert len(buffer) == expected
        assert set(buffer) == {0}, "the warm-up must be silence, not a click"
        ear = h.app.status()["ear"]
        assert ear["warmups"] == 1
        assert ear["warmup_failures"] == 0

    def test_the_warm_up_is_not_a_turn_and_not_a_reply(self, harness: Any) -> None:
        h = harness()
        h.clear()
        h.app.attach_ear("host", FakeEndpoint())
        assert h.events("reply") == []
        status = h.app.status()
        assert status["turns"]["completed"] == 0
        assert status["transcripts"]["received"] == 0

    def test_a_warm_up_that_fails_is_counted_never_recorded(self, harness: Any) -> None:
        """A convenience that fails is not a fault; the count is the visibility."""

        class Deaf(FakeEndpoint):
            def play(self, frames: bytes) -> None:
                raise RuntimeError("no player")

        h = harness()
        handover = h.app.attach_ear("host", Deaf())

        assert handover.attached is True, "a failed warm-up must not fail the attach"
        ear = h.app.status()["ear"]
        assert ear["warmups"] == 0
        assert ear["warmup_failures"] == 1
        assert h.events("degradation") == []
        assert h.ledger_codes() == []

    def test_each_handover_warms_the_new_ear_up(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="a")
        second = FakeEndpoint(name="b")
        h.app.attach_ear("a", first)
        h.app.attach_ear("b", second)
        assert len(first.played) == 1
        assert len(second.played) == 1
        assert h.app.status()["ear"]["warmups"] == 2

    def test_the_pump_drains_through_the_voices_own_api(self, harness: Any) -> None:
        """A voice with NO ``feature_frames`` attribute still gets drained."""

        class DrainOnly:
            def __init__(self) -> None:
                self.calls: list[int] = []

            def drain_features(self, max_n: int = 256) -> list[dict[str, object]]:
                self.calls.append(max_n)
                if len(self.calls) > 1:
                    return []
                return [
                    {
                        "level_db": -30.0,
                        "noise_floor_db": -96.0,
                        "zero_crossing_hz": 120.0,
                        "env": "AAAA",
                    }
                ]

        h = harness()
        h.app._voice = DrainOnly()
        h.app.pump()
        assert h.app._voice.calls == [app_module.MAX_FEATURE_DRAIN]
        out = [e for e in h.events("features") if e.data["direction"] == "out"]
        assert len(out) == 1

    def test_a_voice_whose_drain_raises_is_recorded_once(self, harness: Any) -> None:
        class Hostile:
            def drain_features(self, max_n: int = 256) -> Any:
                raise RuntimeError("no")

        h = harness()
        h.app._voice = Hostile()
        for _ in range(50):
            h.app.pump()
        assert app_module.APP_FEATURES_FAILED in h.ledger_codes()
        records = [c for c in h.ledger_codes() if c == app_module.APP_FEATURES_FAILED]
        assert len(records) == 1, "a per-pump fault flooded the ledger"

    def test_detaching_leaves_a_voice_that_still_publishes_the_reply(self, harness: Any) -> None:
        h = harness()
        endpoint = FakeEndpoint()
        h.app.attach_ear("host", endpoint)
        h.app.detach_ear()
        played_before = len(endpoint.played)  # the attach warm-up, and nothing else
        h.clear()
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert [e.data["text"] for e in h.events("reply")] == [REPLY]
        assert len(endpoint.played) == played_before, "a detached endpoint was played into"


class TestStopWritesNothingToStderr:
    """A stop must leave ``daemon.err`` empty — checked in a real child process.

    The futures machinery prints ``RuntimeError: Event loop is closed`` from a
    done-callback that no caller can catch, so an in-process assertion cannot
    see it: it arrives on the interpreter's own stderr, from a thread, at
    whatever moment the collector runs. This test therefore runs a whole
    start/turn/stop in a CHILD and reads what the child printed — which is
    exactly what ``daemon.err`` is.
    """

    SCRIPT = """
import asyncio, io, sys, threading
from types import SimpleNamespace
from embodiment.bus import Bus
from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon.app import AppConfig, AppFactories, DaemonApp
from embodiment.daemon.state import DaemonState
from embodiment.memory import MemorySeams, RoomMemory, SemanticRecall


class Ears:
    def __init__(self, rate=24000):
        self.q = None
        self.rate = rate

    async def connect(self):
        self.q = asyncio.Queue()
        return True

    def send_audio(self, pcm):
        return True

    async def events(self):
        while True:
            item = await self.q.get()
            if item is None:
                return
            yield item

    async def close(self, deadline=None):
        await asyncio.sleep(0.2)
        if self.q is not None:
            self.q.put_nowait(None)
        return SimpleNamespace(graceful=True)

    def status(self):
        return {"connected": True}


root = sys.argv[1]
state = DaemonState(root + "/state")
bus = Bus()
memory = RoomMemory(
    root + "/memory",
    scope="gwen",
    seams=MemorySeams(
        recall_fn=lambda q, **k: SimpleNamespace(ok=True, records=[], degradation=None),
        remember_fn=lambda t, **k: SimpleNamespace(ok=True, record_id="r", degradation=None),
    ),
    semantic=SemanticRecall(embed_probe=lambda: False),
)
app = DaemonApp(
    config=AppConfig(poll_interval_s=0.01, shutdown_deadline=2.0),
    state=state,
    bus=bus,
    memory=memory,
    complete=lambda messages, tools=None: ModelResponse(content="shalom"),
    factories=AppFactories(ears=lambda rate: Ears(rate), voice=lambda ep: None),
)
stop = threading.Event()
thread = threading.Thread(target=lambda: app.run(stop), daemon=True)
thread.start()
import time as _t
_t.sleep(0.5)
stop.set()
thread.join(timeout=10)
memory.close(deadline=1.0)
bus.close(deadline=1.0)
del app, bus, memory, state
import gc
gc.collect()
_t.sleep(0.3)
print("OK", flush=True)
"""

    def test_a_full_run_and_stop_prints_nothing_to_stderr(self, tmp_path: Path) -> None:
        import subprocess  # noqa: S404 - a child is the only place this is visible

        script = tmp_path / "run_daemon.py"
        script.write_text(self.SCRIPT, encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path / "home"),
            "TMPDIR": str(tmp_path / "tmp"),
            "PYTHONPATH": str(Path.cwd()),
        }
        for directory in (tmp_path / "home", tmp_path / "tmp", tmp_path / "state"):
            directory.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(  # noqa: S603 - our own interpreter, our own script
            [sys.executable, str(script), str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )
        assert "OK" in result.stdout, result.stderr
        assert result.returncode == 0, result.stderr
        assert result.stderr == "", f"a stop wrote to stderr:\n{result.stderr}"


class TestLoopbackOrigins:
    """A default install's dashboard at http://127.0.0.1:8823 must pass its own POSTs.

    Browsers send ``Origin`` on every POST, and the guard refuses any Origin
    that is not allow-listed — so an Origin list built only from
    ``EMBODIMENT_ALLOWED_HOSTS`` refused Start/Stop/Mute on every default
    install with ``http-refused-origin``.
    """

    @pytest.mark.parametrize(
        "origin",
        [
            "http://127.0.0.1:8823",
            "http://localhost:8823",
            "http://[::1]:8823",
            "http://127.0.0.1",
            "https://127.0.0.1:8823",
        ],
    )
    def test_a_default_install_passes_its_own_control_posts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str
    ) -> None:
        from embodiment.http import guard as guard_module

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.delenv(app_module.ENV_ALLOWED_HOSTS, raising=False)
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)

        application = app_module.main()
        try:
            guard = _RecordingServer.captured["guard"]
            secret = guard.config.install_secret
            assert secret
            host = origin.split("://", 1)[1]
            decision = guard.check(
                "POST",
                "/api/control/mute",
                {"host": host, "origin": origin, "authorization": f"Bearer {secret}"},
            )
            assert decision.allowed is True, decision.to_dict()
            assert decision.code != guard_module.REFUSED_ORIGIN_CODE
        finally:
            application.close(deadline=2.0)

    def test_an_unlisted_origin_is_still_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.http import guard as guard_module

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.delenv(app_module.ENV_ALLOWED_HOSTS, raising=False)
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)

        application = app_module.main()
        try:
            guard = _RecordingServer.captured["guard"]
            secret = guard.config.install_secret
            decision = guard.check(
                "POST",
                "/api/control/mute",
                {
                    "host": "127.0.0.1:8823",
                    "origin": "http://evil.example",
                    "authorization": f"Bearer {secret}",
                },
            )
            assert decision.allowed is False
            assert decision.code == guard_module.REFUSED_ORIGIN_CODE
        finally:
            application.close(deadline=2.0)

    def test_loopback_origin_hosts_carry_the_bound_port_and_bracket_ipv6(self) -> None:
        hosts = app_module.loopback_origin_hosts(8823)
        assert "127.0.0.1:8823" in hosts
        assert "127.0.0.1" in hosts
        assert "localhost:8823" in hosts
        assert "[::1]:8823" in hosts
        assert "[::1]" in hosts
        assert not any(h.startswith("::") for h in hosts), hosts
        # Distinct entries; a browser would never send the unbracketed form.
        assert len(hosts) == len(set(hosts))
