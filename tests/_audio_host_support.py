"""Shared fakes, helpers and fixtures for the ``test_audio_host`` parts (moved unchanged)."""

from __future__ import annotations

import json
import struct
import subprocess  # nosec B404 - test-only, fixed argv, real small Python children
import sys
import time
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parents[1]


CAPTURE_BINARIES = {"arecord", "pw-record"}


PLAYBACK_BINARIES = {"aplay", "pw-play"}


# ---------------------------------------------------------------------------
# fakes: a real small Python child stands in for arecord/aplay/pw-record/pw-play
# ---------------------------------------------------------------------------


def _import_numpy_real():
    import numpy

    return numpy


def _pcm16(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}h", *values)


def _silence_frame(n_samples: int = 480) -> bytes:
    return b"\x00\x00" * n_samples


def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _fake_which(available: set[str]) -> Callable[[str], str | None]:
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in available else None

    return which


#: A capture child: streams a fixed 2ch/16-bit tone (channel 0 = 100,
#: channel 1 = 9000, matching the measured reSpeaker "channel 1 is better"
#: scenario) in small chunks, forever, until killed. Never terminates on
#: its own, so it exercises the terminate/kill path in _stop_capture.
_CAPTURE_STREAM_SCRIPT = """
import struct, sys, time
frame = struct.pack("<hh", 100, 9000) * 160  # 160 stereo frames per chunk
try:
    while True:
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
        time.sleep(0.005)
except BrokenPipeError:
    pass
"""


#: A capture child that emits exactly one chunk then exits cleanly — used to
#: prove a capture subprocess ending on its own is recorded, not silent.
_CAPTURE_ENDS_SCRIPT = """
import struct, sys
frame = struct.pack("<hh", 100, 9000) * 160
sys.stdout.buffer.write(frame)
sys.stdout.buffer.flush()
"""


#: A playback child: reads all of stdin, writes the TOTAL BYTE COUNT it saw
#: to the path in argv[1] (never the audio itself) on EOF. With no argv[1]
#: (a test that doesn't care what was "played"), it just reads to EOF and
#: writes nothing — never a stray file in the test process's cwd.
_PLAYBACK_SINK_SCRIPT = """
import sys
data = sys.stdin.buffer.read()
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", encoding="utf-8") as fh:
        fh.write(str(len(data)))
"""


#: A playback child that reads a small amount then exits immediately —
#: subsequent writes to its stdin raise BrokenPipeError/OSError for real.
_PLAYBACK_DIES_SCRIPT = """
import sys
sys.stdin.buffer.read(4)
"""


# ---------------------------------------------------------------------------
# round 7: a fake `pw-dump` graph — a device (array) with a Sink+Source, a
# SECOND device (the HDMI monitor's sink) that is NOT the array, and the
# ability to synthesize a Stream node + Link for a just-spawned capture/
# playback child, either linked correctly or (to prove the mismatch is
# caught) linked to the wrong node, or not linked at all.
# ---------------------------------------------------------------------------

PW_SINK_ID = 48


PW_SOURCE_ID = 49


PW_HDMI_SINK_ID = 62


PW_ARRAY_DEVICE_ID = 1


PW_HDMI_DEVICE_ID = 2


def _pw_device_nodes() -> list[dict]:
    return [
        {
            "id": PW_SINK_ID,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "alsa_output.usb-Seeed_XVF3800.stereo",
                    "node.description": "reSpeaker XVF3800 4-Mic Array",
                    "device.id": PW_ARRAY_DEVICE_ID,
                }
            },
        },
        {
            "id": PW_SOURCE_ID,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "media.class": "Audio/Source",
                    "node.name": "alsa_input.usb-Seeed_XVF3800.stereo",
                    "node.description": "reSpeaker XVF3800 4-Mic Array",
                    "device.id": PW_ARRAY_DEVICE_ID,
                }
            },
        },
        {
            "id": PW_HDMI_SINK_ID,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "alsa_output.pci-0000_00_01.0.hdmi-stereo",
                    "node.description": "NVIDIA HDMI",
                    "device.id": PW_HDMI_DEVICE_ID,
                }
            },
        },
    ]


class FakePwDumpState:
    """Controls what the fake `pw-dump` binary reports.

    ``resolvable=False`` simulates `pw-dump` being missing/unparsable.
    ``default_link_playback``/``default_link_capture`` (a node id, or
    ``None`` for "never links") decide what a NEWLY spawned pw-play/
    pw-record child is reported as linked to — default: the array's own
    sink/source, so every EXISTING test (which never configures this) keeps
    exercising the "verified" path without change.
    """

    def __init__(
        self,
        *,
        resolvable: bool = True,
        default_link_playback: int | None = PW_SINK_ID,
        default_link_capture: int | None = PW_SOURCE_ID,
    ):
        self.resolvable = resolvable
        self.default_link_playback = default_link_playback
        self.default_link_capture = default_link_capture
        self._streams: list[dict] = []
        self._next_id = 5000

    def note_spawned(self, pid: int, *, playback: bool) -> None:
        media_class = "Stream/Output/Audio" if playback else "Stream/Input/Audio"
        linked_to = self.default_link_playback if playback else self.default_link_capture
        self._streams.append({"pid": pid, "media_class": media_class, "linked_to": linked_to})

    def dump_json(self) -> bytes | None:
        if not self.resolvable:
            return None
        objs = list(_pw_device_nodes())
        for stream in self._streams:
            stream_id = self._next_id
            self._next_id += 1
            objs.append(
                {
                    "id": stream_id,
                    "type": "PipeWire:Interface:Node",
                    "info": {
                        "props": {
                            "media.class": stream["media_class"],
                            "application.process.id": stream["pid"],
                            "application.name": (
                                "pw-play"
                                if stream["media_class"] == "Stream/Output/Audio"
                                else "pw-record"
                            ),
                            "node.name": f"stream-{stream_id}",
                        }
                    },
                }
            )
            if stream["linked_to"] is not None:
                link_id = self._next_id
                self._next_id += 1
                if stream["media_class"] == "Stream/Output/Audio":
                    out_id, in_id = stream_id, stream["linked_to"]
                else:
                    out_id, in_id = stream["linked_to"], stream_id
                objs.append(
                    {
                        "id": link_id,
                        "type": "PipeWire:Interface:Link",
                        "info": {"output-node-id": out_id, "input-node-id": in_id},
                    }
                )
        return json.dumps(objs).encode("utf-8")


def _make_popen(
    capture_script: str = _CAPTURE_STREAM_SCRIPT,
    playback_script: str = _PLAYBACK_SINK_SCRIPT,
    sink_path: Path | None = None,
    fail_binaries: frozenset[str] = frozenset(),
    pw_state: FakePwDumpState | None = None,
    wpctl_output: str | None = None,
    wpctl_fail: bool = False,
    wpctl_argv: list[list[str]] | None = None,
    playback_argv: list[list[str]] | None = None,
):
    """Build a `popen` callable HostEndpoint can use instead of subprocess.Popen.

    Ignores the specific binary name (arecord/pw-record/aplay/pw-play) and
    launches the corresponding REAL Python child instead, preserving every
    stdin/stdout/stderr kwarg HostEndpoint itself passed — so the actual
    pipe wiring is exercised for real, only the "which real binary" part is
    substituted. `pw-dump` is answered from *pw_state* (a fresh, default
    "everything resolves to the array" state when not given), also via a
    real child that just prints the fixture JSON — never a mock.

    Round 8: `wpctl` is answered from *wpctl_output* (defaults to a loud,
    unmuted "Volume: 1.00\\n" so no EXISTING pipewire test starts seeing a
    surprise quiet-degradation event); *wpctl_fail* makes the fake binary
    itself unresolvable/erroring. *wpctl_argv*/*playback_argv*, when given,
    collect every argv this fake popen was called with for that binary, so a
    test can assert on the flags HostEndpoint actually built.
    """
    state = pw_state if pw_state is not None else FakePwDumpState()
    volume_text = "Volume: 1.00\n" if wpctl_output is None else wpctl_output

    def popen(argv, **kwargs):
        binary = argv[0]
        if binary == "pw-dump":
            payload = state.dump_json()
            if payload is None:
                script = "import sys; sys.exit(1)"
            else:
                script = f"import sys; sys.stdout.buffer.write({payload!r})"
            return subprocess.Popen(  # nosec B603 - fixed argv, test-only
                [sys.executable, "-c", script], **kwargs
            )
        if binary == "wpctl":
            if wpctl_argv is not None:
                wpctl_argv.append(list(argv))
            if wpctl_fail:
                raise OSError("fake: wpctl not actually runnable")
            script = f"import sys; sys.stdout.write({volume_text!r})"
            return subprocess.Popen(  # nosec B603 - fixed argv, test-only
                [sys.executable, "-c", script], **kwargs
            )
        if binary in fail_binaries:
            raise OSError(f"fake: {binary} not actually runnable")
        if binary in CAPTURE_BINARIES:
            cmd = [sys.executable, "-c", capture_script]
        elif binary in PLAYBACK_BINARIES:
            if playback_argv is not None:
                playback_argv.append(list(argv))
            cmd = [sys.executable, "-c", playback_script]
            if sink_path is not None:
                cmd.append(str(sink_path))
        else:
            raise OSError(f"unrecognised fake binary {binary!r}")
        proc = subprocess.Popen(cmd, **kwargs)  # nosec B603 - fixed argv, test-only
        state.note_spawned(proc.pid, playback=binary in PLAYBACK_BINARIES)
        return proc

    return popen


def _read_sink(sink_path: Path, timeout: float = 3.0) -> int:
    """Wait for the playback sink file to appear and return its byte count."""
    _wait_until(sink_path.exists, timeout=timeout)
    time.sleep(0.05)  # let the child finish its own write
    return int(sink_path.read_text(encoding="utf-8").strip() or "0")


# ---------------------------------------------------------------------------
# device auto-detection (/proc/asound/cards)
# ---------------------------------------------------------------------------


def _cards_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "cards"
    path.write_text(text, encoding="utf-8")
    return path
