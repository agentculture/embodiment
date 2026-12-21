"""Fakes and a rig for the barge-in decider tests (``EMBODIMENT_BARGE_DECIDER``)."""

from __future__ import annotations

import dataclasses
import json
import time
from typing import Any, Callable, Optional

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.decider import DeciderAnswer
from embodiment.realtime import wire
from tests._daemon_app_support import _sync_spawn
from tests._daemon_app_support_fakes import FakeEndpoint


class PausableEndpoint(FakeEndpoint):
    """A fake endpoint that can pause: it keeps reading ``playing`` while paused."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.paused = 0
        self.resumed = 0
        self.fail_pause = False

    def pause_playback(self) -> int:
        if self.fail_pause:
            raise RuntimeError("the endpoint refuses to pause")
        self.paused += 1
        return 0

    def resume_playback(self) -> int:
        self.resumed += 1
        return 0


class FakeDecider:
    """Answers ``addressed`` with *probability*, or a declared *code*; records each state."""

    def __init__(self, probability: float = 0.0, code: str = "", raises: bool = False) -> None:
        self.probability = probability
        self.code = code
        self.raises = raises
        self.states: list[str] = []
        self.questions: list[dict] = []

    def ask(self, state: str, questions: dict) -> DeciderAnswer:
        self.states.append(state)
        self.questions.append(dict(questions))
        if self.raises:
            raise RuntimeError("the decider client broke")
        if self.code:
            return DeciderAnswer(code=self.code, latency_s=0.01)
        return DeciderAnswer(probabilities={"addressed": self.probability}, latency_s=0.01)


class Rig:
    """A harness app with a pausable ear that has spoken one reply and is still sounding."""

    def __init__(self, harness: Any, *, on: bool = True, decider: Any = None, **kw: Any) -> None:
        self.endpoint = kw.pop("endpoint", None) or PausableEndpoint(name="host")
        self.decider = decider
        lanes = app_module.AppLanes(recall_spawn=_sync_spawn, barge_decider=decider)
        config = AppConfig(poll_interval_s=0.01, barge_decider=on)
        complete = kw.pop("complete", None)
        extra = {"complete": complete} if complete is not None else {}
        self.h = harness(
            config=dataclasses.replace(config, **kw),
            lanes=lanes,
            endpoints=lambda: self.endpoint,
            **extra,
        )
        self.app = self.h.app
        self.timers: list[tuple[float, Optional[Callable[[], None]]]] = []
        self.app._barge_spawn = lambda job: job()
        self.app._barge_timer = lambda delay, job: self.timers.append((delay, job))
        self.app.start()
        self.app.run_turn("what is the tide in Haifa")
        self.turns_before = self.app.status()["turns"]["completed"]
        self.stops_before = self.endpoint.stopped_playback

    def onset(self, item: str = "i1") -> None:
        self.app._on_event(wire.SpeechStarted(item_id=item))

    def stopped(self, item: str = "i1") -> None:
        self.app._on_event(wire.SpeechStopped(item_id=item))

    def transcript(self, text: str, item: str = "i1") -> None:
        self.app._on_event(wire.TranscriptionCompleted(text=text, item_id=item))

    def fire(self, delay: float) -> int:
        """Run every armed bound of *delay* not run yet; how many ran."""
        ran = 0
        for index, (armed, job) in enumerate(list(self.timers)):
            if armed == delay and job is not None:
                self.timers[index] = (armed, None)
                job()
                ran += 1
        return ran

    def armed(self) -> list[float]:
        return [delay for delay, job in self.timers if job is not None]

    def status(self) -> dict[str, Any]:
        return self.app.status()["barge_decider"]

    def stops(self) -> int:
        return self.endpoint.stopped_playback - self.stops_before

    def wait_turns(self, count: int, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.app.status()["turns"]["completed"] >= self.turns_before + count:
                return True
            time.sleep(0.02)
        return False

    def heard_rows(self) -> list[dict[str, Any]]:
        session = self.app._session
        path: Optional[Any] = getattr(getattr(session, "transcript", None), "path", None)
        if path is None or not path.exists():
            return []
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        return [row for row in rows if row.get("role") == "heard"]
