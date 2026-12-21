"""Shared fakes of the daemon application tests: endpoint, ears, popen, spawn, tts, drain."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional

from embodiment.audio.endpoint import EndpointCloseReport
from embodiment.contract import ModelResponse

SPEECH = "שלום גוון"


#: The wall clock every harness-built app reads unless a test injects its own.
FROZEN_NOW = datetime(2026, 9, 22, 18, 40, 7, tzinfo=timezone.utc)


REPLY = "שלום לך."


# ── fakes ─────────────────────────────────────────────────────────────────────


class FakeEndpoint:
    """An :class:`~embodiment.audio.endpoint.AudioEndpoint` that records everything."""

    def __init__(self, *, name: str = "fake", fail_on: str = "", sample_rate: int = 24000) -> None:
        self.name = name
        self._sample_rate = sample_rate
        self.fail_on = fail_on
        self.on_frame: Any = None
        self.attached = False
        self.capturing = False
        self.played: list[bytes] = []
        self.stopped_playback = 0
        self.closed = False
        self._muted = False
        self._playing = False

    def _maybe_fail(self, what: str) -> None:
        if self.fail_on == what:
            raise RuntimeError(f"endpoint refuses to {what}")

    def attach(self) -> None:
        self._maybe_fail("attach")
        self.attached = True

    def detach(self) -> None:
        self.attached = False
        self.capturing = False

    def start_capture(self, on_frame: Any) -> None:
        self._maybe_fail("start_capture")
        self.on_frame = on_frame
        self.capturing = True

    def stop_capture(self) -> None:
        self.capturing = False

    def play(self, frames: bytes) -> None:
        self.played.append(bytes(frames))
        self._playing = True

    def stop_playback(self) -> int:
        self.stopped_playback += 1
        self._playing = False
        return 0

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def mute(self, muted: bool) -> None:
        self._muted = bool(muted)

    @property
    def muted(self) -> bool:
        return self._muted

    def close(self, deadline: float) -> EndpointCloseReport:
        self.closed = True
        self.capturing = False
        self.attached = False
        return EndpointCloseReport(
            capture_thread_stopped=True,
            writer_thread_stopped=True,
            samples_discarded=0,
            elapsed_s=0.0,
        )

    def status(self) -> dict[str, object]:
        return {"name": self.name, "attached": self.attached, "capturing": self.capturing}


class FakeEars:
    """An ears-only realtime client: one async connect, one event stream, one close."""

    def __init__(
        self,
        *,
        connect_ok: bool = True,
        events: tuple[Any, ...] = (),
        connect_delay: float = 0.0,
        close_delay: float = 0.0,
        graceful: bool = True,
        sample_rate: int = 24000,
    ) -> None:
        self.sample_rate = sample_rate
        self.connect_ok = connect_ok
        self.connect_delay = connect_delay
        self.close_delay = close_delay
        self.graceful = graceful
        self.close_deadlines: list[Optional[float]] = []
        self.initial = list(events)
        self.sent: list[bytes] = []
        self.connect_calls = 0
        self.closed = False
        self._queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ready = threading.Event()

    async def connect(self) -> bool:
        self.connect_calls += 1
        self.closed = False
        if self.connect_delay:
            await asyncio.sleep(self.connect_delay)
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        for event in self.initial:
            self._queue.put_nowait(event)
        self._ready.set()
        return self.connect_ok

    def send_audio(self, pcm: bytes) -> bool:
        self.sent.append(bytes(pcm))
        return True

    async def events(self) -> Any:
        assert self._queue is not None
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    async def close(self, deadline: Optional[float] = None) -> Any:
        self.close_deadlines.append(deadline)
        if self.close_delay:
            await asyncio.sleep(self.close_delay)
        self.closed = True
        if self._queue is not None:
            self._queue.put_nowait(None)
        return SimpleNamespace(graceful=self.graceful)

    def status(self) -> dict[str, Any]:
        return {"connected": self.connect_ok and not self.closed, "fake": True}

    # test-side driving
    def emit(self, event: Any, *, timeout: float = 15.0) -> None:
        assert self._ready.wait(timeout), "ears never connected"
        assert self._loop is not None
        assert self._queue is not None
        self._loop.call_soon_threadsafe(self._queue.put_nowait, event)


class _LiveStdout:
    """A pipe that stays open until the child is told to stop.

    A ``BytesIO`` returns EOF on the first read, which the real endpoint
    correctly reads as "the capture child exited" and degrades on — so a fake
    child needs a stdout that blocks the way a live one does.
    """

    def __init__(self, process: "_FakePopen") -> None:
        self._process = process

    def read(self, size: int = -1) -> bytes:
        while self._process.returncode is None:
            time.sleep(0.005)
        return b""

    def close(self) -> None:
        return None


class _FakePopen:
    """A child process that starts, stays up, produces nothing, and exits when told.

    Stands in for ``pw-record``/``pw-play`` so a test can exercise the paths
    past the PATH probe without spawning a real audio process. Nothing here
    ever reaches PipeWire or ALSA.
    """

    def __init__(self, argv: Any = (), **kwargs: Any) -> None:
        self.argv = argv
        self.returncode: Optional[int] = None
        self.stdout = _LiveStdout(self)
        self.stdin = io.BytesIO()
        self.stderr = io.BytesIO()

    def poll(self) -> Optional[int]:
        return self.returncode

    def wait(self, timeout: Optional[float] = None) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        if self.returncode is None:
            self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9


class HeldSpawn:
    """Hold every recall job until the test says when it lands."""

    def __init__(self) -> None:
        self.jobs: list[Any] = []

    def __call__(self, job: Any) -> None:
        self.jobs.append(job)

    def land(self) -> None:
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            job()


class ScriptedComplete:
    """A model seam that answers from a script and keeps every system prompt."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies) or [REPLY]
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        system = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
        self.prompts.append(system)
        reply = self.replies[min(len(self.prompts) - 1, len(self.replies) - 1)]
        return ModelResponse(content=reply, prompt_tokens=3, completion_tokens=4)


class FakeTts:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, sentence: str, config: Any) -> bytes:
        self.calls.append(sentence)
        return b"\x01\x00" * 240


class BlockingDrain:
    """A drain whose pass blocks until released, to prove pump never waits on it."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.budgets: list[float] = []
        self.order: Optional[list[str]] = None

    def drain_once(self, budget: float) -> Any:
        self.budgets.append(budget)
        if self.order is not None:
            self.order.append("drain")
        self.release.wait(5.0)
        return SimpleNamespace(batches_done=(), batches_failed=(), records_applied=0)

    def status(self) -> dict[str, Any]:
        return {"inbox": {"pending": 3, "done": 1, "failed": 0, "oldest_pending_age_s": 2.0}}
