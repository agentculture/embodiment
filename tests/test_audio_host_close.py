"""The audio host: close, the reaping of children and the attacks on the surface."""

from __future__ import annotations

import threading
import time

from embodiment.audio.host import HostEndpoint
from tests._audio_host_support import _fake_which, _make_popen, _silence_frame, _wait_until

# ---------------------------------------------------------------------------
# close(deadline): bounded, reports what could not be released
# ---------------------------------------------------------------------------


def test_close_report_shape(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    report = endpoint.close(2.0)
    assert report.capture_thread_stopped is True
    assert report.writer_thread_stopped is True
    assert report.samples_discarded == 0
    assert report.elapsed_s >= 0.0
    assert report.streams_close_failed == 0
    assert endpoint.status()["close_report"] == report.to_dict()


def test_close_terminates_the_capture_subprocess_promptly():
    """The capture child streams FOREVER until killed — close() must not hang."""
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: len(received) >= 1)

    start = time.perf_counter()
    endpoint.close(2.0)
    elapsed = time.perf_counter() - start
    assert elapsed < 2.5

    alive = [
        t.name for t in threading.enumerate() if "embodiment-audio-host" in t.name and t.is_alive()
    ]
    assert alive == [], f"threads still alive after close: {alive}"


_CAPTURE_IGNORES_SIGTERM_SCRIPT = """
import signal, struct, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
frame = struct.pack("<hh", 100, 9000) * 160
while True:
    sys.stdout.buffer.write(frame)
    sys.stdout.buffer.flush()
    time.sleep(0.005)
"""


def test_round7b_finding2_unreaped_child_is_tracked_and_reaped_later():
    """A child that ignores SIGTERM forces the SIGKILL escalation; with a
    ~0 s wait budget the OS cannot confirm the death in time, so the Popen
    must land in children_unreaped rather than being silently dropped (a
    zombie until this process happens to reap it). A LATER close() with a
    real budget, after the (already SIGKILLed) child has had time to
    actually exit, must reap it and report 0.
    """
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(capture_script=_CAPTURE_IGNORES_SIGTERM_SCRIPT),
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: len(received) >= 1)

    report = endpoint.close(0.0)  # ~0s budget: SIGKILL fires, confirmation cannot land in time
    assert report.children_unreaped >= 1
    assert endpoint.status()["close_report"]["children_unreaped"] == report.children_unreaped

    # The child is already SIGKILLed (unignorable) — give the OS a moment
    # to actually finish tearing it down, then a real close() must reap it.
    time.sleep(0.3)
    report2 = endpoint.close(2.0)
    assert report2.children_unreaped == 0


_PLAYBACK_IGNORES_EOF_AND_SIGTERM_SCRIPT = """
import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdin.buffer.read(4)
while True:
    time.sleep(0.05)
"""


def test_finding6_close_deadline_holds_against_a_player_that_ignores_eof_and_sigterm():
    """Review finding 6: `_stop_playback_internal` on a drain TimeoutExpired
    called `_terminate_process(proc)` with its DEFAULT 3 s + 3 s while the
    daemon calls `close(1.0)` — the close overran its deadline by seconds.
    The remaining budget must be passed through: close never exceeds its
    deadline by more than one slice."""
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(playback_script=_PLAYBACK_IGNORES_EOF_AND_SIGTERM_SCRIPT),
    )
    endpoint.play(_silence_frame(4800))
    _wait_until(lambda: endpoint.status()["playback_written_samples"] > 0)

    start = time.perf_counter()
    report = endpoint.close(1.0)
    elapsed = time.perf_counter() - start

    assert elapsed < 1.2, f"close(1.0) took {elapsed:.2f} s"
    assert report.elapsed_s < 1.2
    # The player was SIGKILLed inside the budget, not abandoned.
    assert report.children_unreaped == 0
    assert report.streams_close_failed == 0


def test_close_is_idempotent_and_bounded(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    endpoint.start_capture(lambda _f: None)
    endpoint.play(_silence_frame())
    start = time.monotonic()
    endpoint.close(1.0)
    endpoint.close(1.0)
    endpoint.close(0.0)
    elapsed = time.monotonic() - start
    assert elapsed < 5.0


# ---------------------------------------------------------------------------
# attacks
# ---------------------------------------------------------------------------


def test_attack_mute_called_one_hundred_thousand_times_bounds_memory_stays_exact():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    for i in range(100_000):
        endpoint.mute(i % 2 == 0)
    assert endpoint.status()["mute_event_count"] == 100_000
    assert len(endpoint.events) <= 1000
    endpoint.close(1.0)


def test_attack_play_called_two_thousand_times_never_blocks_caller_long(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    frame = _silence_frame()
    start = time.monotonic()
    for _ in range(2_000):
        endpoint.play(frame)
    elapsed = time.monotonic() - start
    assert elapsed < 5.0
    endpoint.close(2.0)


def test_attack_repeated_start_stop_capture_never_leaks_or_raises():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    for _ in range(10):
        endpoint.start_capture(lambda _f: None)
        endpoint.stop_capture()
    endpoint.close(2.0)
    alive = [
        t.name for t in threading.enumerate() if "embodiment-audio-host" in t.name and t.is_alive()
    ]
    assert alive == []


def test_attack_wrong_type_to_play_never_raises():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    endpoint.play(object())  # type: ignore[arg-type]
    endpoint.play(None)  # type: ignore[arg-type]
    endpoint.play(b"")
    endpoint.close(1.0)


# ---------------------------------------------------------------------------
# safe_reason: no exception message, no stderr text, in any record
# ---------------------------------------------------------------------------


def test_open_failure_reason_never_contains_the_raw_exception_message():
    marker = "SECRET-ARECORD-PATH-MARKER"

    def failing_popen(argv, **kwargs):
        raise OSError(f"cannot open device at {marker}")

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=failing_popen)
    endpoint.start_capture(lambda _f: None)
    reason = endpoint.status()["degradation_in"]["reason"]
    assert marker not in reason
    endpoint.close(1.0)


def test_capture_ended_reason_never_contains_raw_stderr_text():
    marker = "SECRET-STDERR-DEVICE-PATH-MARKER"
    script = f"""
import sys
sys.stderr.write({marker!r})
sys.stderr.flush()
"""
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(capture_script=script)
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint.status()["degradation_in"] is not None)
    reason = endpoint.status()["degradation_in"]["reason"]
    assert marker not in reason
    assert "chars" in reason
    assert "fp:" in reason
    endpoint.close(2.0)


# ---------------------------------------------------------------------------
# privacy — no audio bytes ever written to disk (this module never writes any)
# ---------------------------------------------------------------------------


def test_privacy_no_audio_bytes_written_to_disk(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    sink = tmp_path / "sink.txt"  # OUTSIDE the scanned cwd — the test fixture's own file
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: len(received) >= 1)
    endpoint.play(_silence_frame(480))
    endpoint.mute(True)
    endpoint.mute(False)
    endpoint.close(2.0)

    files = [p for p in work_dir.rglob("*") if p.is_file()]
    assert files == [], f"unexpected files written during a fake audio session: {files}"
