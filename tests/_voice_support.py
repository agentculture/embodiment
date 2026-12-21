"""Shared fakes and helpers of the voice tests (split from test_voice.py)."""

from __future__ import annotations

import json
import math
import struct
import threading
import time
from typing import Optional

from embodiment.audio.endpoint import EndpointCloseReport


class FakePlayer:
    """A minimal, thread-safe double satisfying the AudioEndpoint Protocol shape.

    ``play()`` returns at once and ``playing`` flips True immediately and
    stays True until ``stop_playback()`` is called — a simple, deterministic
    fake, distinct from :class:`QueueingEndpoint` below (which more closely
    mirrors a real ``HostEndpoint``'s queue-and-drain-later shape, used by the
    round 2 pacing tests).
    """

    def __init__(self, *, discarded_to_return: int = 4800) -> None:
        self.play_calls: list[bytes] = []
        self.stop_calls = 0
        self.discarded_to_return = discarded_to_return
        self._lock = threading.Lock()
        self._playing = False
        self._muted = False

    def attach(self) -> None:
        pass

    def detach(self) -> None:
        pass

    def start_capture(self, on_frame) -> None:  # noqa: ANN001 - test double
        pass

    def stop_capture(self) -> None:
        pass

    def play(self, frames: bytes) -> None:
        with self._lock:
            self.play_calls.append(frames)
            self._playing = True

    def stop_playback(self) -> int:
        with self._lock:
            self.stop_calls += 1
            discarded = self.discarded_to_return if self._playing else 0
            self._playing = False
            return discarded

    @property
    def playing(self) -> bool:
        with self._lock:
            return self._playing

    def mute(self, muted: bool) -> None:
        self._muted = bool(muted)

    @property
    def muted(self) -> bool:
        return self._muted

    def close(self, deadline: float) -> EndpointCloseReport:
        return EndpointCloseReport(
            capture_thread_stopped=True,
            writer_thread_stopped=True,
            samples_discarded=0,
            elapsed_s=0.0,
        )

    def status(self) -> dict[str, object]:
        return {"attached": True, "capturing": False, "playing": self.playing, "muted": self.muted}


class RaisingPlayPlayer(FakePlayer):
    """Endpoint whose ``play`` breaks its own never-raise contract, on purpose."""

    def play(self, frames: bytes) -> None:
        raise RuntimeError("device yanked mid-write")


class RaisingStopPlayer(FakePlayer):
    """Endpoint whose ``stop_playback`` breaks its own never-raise contract."""

    def stop_playback(self) -> int:
        raise RuntimeError("device gone")


class QueueingEndpoint:
    """Shaped like a real ``HostEndpoint``: ``play()`` queues and returns at
    once; nothing drains on its own — only an explicit ``stop_playback()``
    clears the queue and reports how many samples were discarded. This is the
    shape the round 2 probe used (``scratchpad/probe_t12.py``) to show that
    round 1 fed the feature extractor at enqueue time rather than in real
    time.
    """

    def __init__(self) -> None:
        self.q: list[bytes] = []
        self.discarded_total = 0
        self.stop_calls = 0
        self._lock = threading.Lock()

    def play(self, frames: bytes) -> None:
        with self._lock:
            self.q.append(frames)

    @property
    def playing(self) -> bool:
        with self._lock:
            return bool(self.q)

    def stop_playback(self) -> int:
        with self._lock:
            n = sum(len(f) // 2 for f in self.q)
            self.q.clear()
            self.discarded_total += n
            self.stop_calls += 1
            return n

    def mute(self, muted: bool) -> None:
        pass

    @property
    def muted(self) -> bool:
        return False

    def attach(self) -> None:
        pass

    def detach(self) -> None:
        pass

    def start_capture(self, on_frame) -> None:  # noqa: ANN001 - test double
        pass

    def stop_capture(self) -> None:
        pass

    def close(self, deadline: float) -> EndpointCloseReport:
        return EndpointCloseReport(
            capture_thread_stopped=True,
            writer_thread_stopped=True,
            samples_discarded=0,
            elapsed_s=0.0,
        )

    def status(self) -> dict[str, object]:
        return {}


class FakeBus:
    """A double satisfying only the ``publish(kind, data)`` shape Voice needs."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, object]]] = []

    def publish(self, kind: str, data: dict[str, object]):  # noqa: ANN001, ANN201
        self.published.append((kind, dict(data)))
        return object()


class RaisingBus:
    def publish(self, kind, data):  # noqa: ANN001, ANN201
        raise RuntimeError("broker on fire")


def _tone_pcm(n_samples: int = 800, freq_hz: float = 440.0) -> bytes:
    """One real, non-silent pcm16 block — exactly one FeatureExtractor block by default."""
    samples = [int(12000 * math.sin(2 * math.pi * freq_hz * i / 24000)) for i in range(n_samples)]
    return struct.pack(f"<{n_samples}h", *samples)


def _silence_pcm(n_samples: int) -> bytes:
    return b"\x00\x00" * n_samples


def _wait_until(predicate, *, timeout: float = 3.0, interval: float = 0.005) -> bool:
    """Poll *predicate* until it is true or *timeout* elapses. Returns the final reading."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


# ── http_synthesize: scheme guard, key placement, voice field ───────────────


class _FakeResponse:
    """Satisfies the context-manager + ``read(n)`` shape ``_read_bounded``
    (and the ``with ... as response`` in ``http_synthesize``) needs."""

    def __init__(self, body: bytes = b"") -> None:
        self._body = body
        self._pos = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            chunk = self._body[self._pos :]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk


class _FakeOpener:
    """Injectable in place of :data:`embodiment.voice._REDIRECT_REFUSING_OPENER`
    (the round 4 ``opener=`` seam) — a plain double, not real ``urllib``
    machinery, so these tests never touch a real socket."""

    def __init__(self, response: object = None, *, exc: Optional[BaseException] = None) -> None:
        self._response = response if response is not None else _FakeResponse()
        self._exc = exc
        self.calls = 0
        self.captured: dict[str, object] = {}

    def open(self, request, timeout=None):  # noqa: ANN001
        self.calls += 1
        self.captured["url"] = request.full_url
        self.captured["headers"] = dict(request.headers)
        self.captured["timeout"] = timeout
        self.captured["body"] = json.loads(request.data) if request.data else None
        if self._exc is not None:
            raise self._exc
        return self._response
