"""Shared helpers for the ``test_text_turns`` parts."""

from __future__ import annotations

import io
import struct
import wave

from embodiment.daemon.text_turns import TextTurns

PCM = b"\x01\x00" * 2400  # 0.1 s of pcm16 mono 24 kHz


def make_wav(seconds: float, rate: int = 8000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return out.getvalue()


def make_ogg_opus(seconds: float) -> bytes:
    head = b"OggS" + b"\x00" * 22 + b"OpusHead" + b"\x00" * 11
    last = b"OggS\x00\x04" + struct.pack("<q", int(seconds * 48000)) + b"\x00" * 12
    return head + b"\x00" * 40 + last


class FakeSession:
    def __init__(self):
        self.calls = []

    def add_user(self, text, metadata=None):
        self.calls.append(("user", text))
        self.user_metadata = metadata

    def add_assistant(self, text, metadata=None):
        self.calls.append(("assistant", text))


class FakeEndpoint:
    def __init__(self):
        self.played = 0

    def play(self, *a, **k):
        self.played += 1


def make(**kw):
    recorded = []
    kw.setdefault("run_text_turn", lambda text: f"reply:{text}")
    kw.setdefault("record", lambda c, r: recorded.append((c, r)))
    return TextTurns(**kw), recorded


class _Resp:
    def __init__(self, body):
        self._b = io.BytesIO(body)

    def read(self, n=-1):
        return self._b.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Opener:
    def __init__(self, body):
        self.body = body
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        return _Resp(self.body)


def _wav(seconds: float, *, rate: int, channels: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * channels * int(seconds * rate))
    return out.getvalue()


# ── d6 review round ─────────────────────────────────────────────────────────


class Gate:
    """A conversation gate that admits or refuses, and records the order of calls."""

    def __init__(self, admit=True, log=None):
        self.admit = admit
        self.log = log if log is not None else []

    def hold(self):
        self.log.append("hold")
        return self.admit

    def release(self):
        self.log.append("release")


class LoggingSession(FakeSession):
    def __init__(self, log):
        super().__init__()
        self.log = log

    def add_user(self, text, metadata=None):
        self.log.append("user")
        super().add_user(text)

    def add_assistant(self, text, metadata=None):
        self.log.append("assistant")
        super().add_assistant(text, metadata)
