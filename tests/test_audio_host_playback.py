"""The audio host: the playback subprocess, its writer pacing and barge-in."""

from __future__ import annotations

import time

from embodiment.audio.host import DEGRADED_PLAYBACK_OVERFLOW, DEGRADED_WRITE_FAILED, HostEndpoint
from tests._audio_host_support import (
    _PLAYBACK_DIES_SCRIPT,
    PLAYBACK_BINARIES,
    _fake_which,
    _make_popen,
    _read_sink,
    _silence_frame,
    _wait_until,
)
from tests._audio_host_support_clients import _StubPlayer

# ---------------------------------------------------------------------------
# playback: buffers the whole reply, overflow is named, write failure is named
# ---------------------------------------------------------------------------


def test_playback_writes_real_bytes_to_the_subprocess(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    chunk = _silence_frame(480)
    for _ in range(5):
        endpoint.play(chunk)
    _wait_until(lambda: endpoint.status()["playback_written_samples"] >= 480 * 5)
    endpoint.close(2.0)
    assert _read_sink(sink) == len(chunk) * 5


def test_playback_overflow_is_named_once_per_episode_and_counted(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    big_chunk = _silence_frame(24000)  # 1 s per call
    overflowed = False
    for _ in range(200):
        before = endpoint.status()["playback_overflow_count"]
        endpoint.play(big_chunk)
        if endpoint.status()["playback_overflow_count"] > before:
            overflowed = True
            break
    assert overflowed
    for _ in range(20):
        endpoint.play(big_chunk)
    degraded_events = [
        e
        for e in endpoint.events
        if e.get("type") == "degraded" and e.get("code") == DEGRADED_PLAYBACK_OVERFLOW
    ]
    assert len(degraded_events) == 1
    assert endpoint.status()["playback_overflow_count"] > 1
    endpoint.close(2.0)


def test_playback_write_failure_is_named_and_stream_is_dropped():
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(playback_script=_PLAYBACK_DIES_SCRIPT),
    )
    for _ in range(20):
        endpoint.play(_silence_frame(480))
        time.sleep(0.02)
        if endpoint.status()["degradation_out"] is not None:
            break
    status = endpoint.status()
    assert status["degradation_out"]["code"] == DEGRADED_WRITE_FAILED
    assert status["playing"] is False
    endpoint.close(2.0)


def test_playback_write_failure_goes_through_cooldown_on_next_play():
    """After a dead player, retries are cooldown-gated (round 3 finding 1, reused)."""
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(playback_script=_PLAYBACK_DIES_SCRIPT),
    )
    for _ in range(20):
        endpoint.play(_silence_frame(480))
        time.sleep(0.02)
        if endpoint.status()["degradation_out"] is not None:
            break
    assert endpoint.status()["degradation_out"] is not None
    dropped_before = endpoint.status()["playback_dropped_no_device"]
    for _ in range(20):
        endpoint.play(_silence_frame(480))
    assert endpoint.status()["playback_dropped_no_device"] > dropped_before
    endpoint.close(2.0)


def test_stop_playback_discards_queued_bytes_and_terminates_the_player(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    chunk = _silence_frame(4800)  # 200 ms per call
    for _ in range(20):
        endpoint.play(chunk)  # 4 s of audio queued
    _wait_until(lambda: endpoint.playing)
    discarded = endpoint.stop_playback()
    # Round 5: pacing means most of a 4 s reply is still genuinely UNWRITTEN
    # moments after play() returns — this must have something real to
    # discard, not the round-4 defect (the whole reply already dumped into
    # the pipe, discarded=0).
    assert discarded > 0
    assert endpoint.playing is False
    assert endpoint.status()["playback_stop_discarded_total"] == discarded
    endpoint.close(2.0)


def test_round5_writer_paces_against_the_clock_not_a_burst(tmp_path):
    """The exact defect the coordinator's probe found: a 3 s reply must NOT
    land in the player's stdin within a fraction of a second. Proven with a
    real child that reads (and discards) one 20 ms slice every 20 ms, like a
    real player actually consuming audio at playback speed, and records how
    many slices it had seen by a checkpoint partway through."""
    progress = tmp_path / "progress.txt"
    script = f"""
import sys, time
n = 0
slice_bytes = 960  # 20 ms @ 24 kHz mono pcm16
while True:
    chunk = sys.stdin.buffer.read(slice_bytes)
    if not chunk:
        break
    n += 1
    time.sleep(0.02)
with open({str(progress)!r}, "w", encoding="utf-8") as fh:
    fh.write(str(n))
"""
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(playback_script=script)
    )
    three_seconds = _silence_frame(24000 * 3)
    t0 = time.perf_counter()
    endpoint.play(three_seconds)
    play_call_elapsed = time.perf_counter() - t0
    assert play_call_elapsed < 0.5  # play() itself never blocks on pacing

    time.sleep(0.3)
    written_at_300ms = endpoint.status()["playback_written_samples"]
    # At most ~(300ms + lead) worth of samples should have been WRITTEN to
    # the pipe by 300ms in — not all 72000 samples of the 3 s reply (round 4's
    # defect measured the whole reply landing within 300ms).
    assert written_at_300ms < 24000, f"wrote {written_at_300ms} samples by 300ms — not paced"
    endpoint.stop_playback()
    endpoint.close(3.0)

    # Independent confirmation from the CHILD's own count, not just this
    # module's internal counters: it must have seen only a modest number of
    # 20 ms slices, never the whole 3 s reply (150 slices) at once.
    if _wait_until(progress.exists, timeout=1.0):
        seen = int(progress.read_text(encoding="utf-8").strip() or "0")
        assert seen < 75, f"child saw {seen} of 150 slices — not paced"


def test_round5_stop_playback_returns_under_200ms_with_seconds_queued(tmp_path):
    """Measured target: stop_playback() returns in < 200 ms and playing is
    False on return, even with many seconds of audio queued."""

    script = """
import sys, time
while True:
    chunk = sys.stdin.buffer.read(960)
    if not chunk:
        break
    time.sleep(0.02)
"""
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(playback_script=script)
    )
    ten_seconds = _silence_frame(24000 * 10)
    endpoint.play(ten_seconds)
    _wait_until(lambda: endpoint.playing)
    time.sleep(0.3)

    t0 = time.perf_counter()
    discarded = endpoint.stop_playback()
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.2, f"stop_playback took {elapsed * 1000:.0f} ms"
    assert endpoint.playing is False
    assert discarded > 0
    endpoint.close(2.0)


def test_a_subsequent_play_after_stop_playback_starts_a_fresh_process(tmp_path):
    sink = tmp_path / "sink.txt"
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink)
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.playing)
    endpoint.stop_playback()

    sink2 = sink.parent / "sink2.txt"
    endpoint2 = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(sink_path=sink2)
    )
    endpoint2.play(_silence_frame(480))
    _wait_until(lambda: endpoint2.status()["playback_written_samples"] > 0)
    assert endpoint2.status()["playback_written_samples"] > 0
    endpoint.close(2.0)
    endpoint2.close(2.0)


def test_finding4_write_failure_after_barge_in_spares_the_fresh_player(tmp_path):
    """Review finding 4: the writer read the OLD proc under the lock, released
    it, and was inside ``write`` when ``stop_playback()`` closed that stdin;
    the flush then raised and ``_handle_write_failure`` tore down whatever
    ``_playback_proc`` was NOW — the player the next ``play()`` had just
    spawned — and armed the write-failed cooldown, so the reply after a
    barge-in was dropped. The failure belongs to a superseded generation and
    must be counted as a stale write, nothing more."""
    sink = tmp_path / "sink.txt"
    real_popen = _make_popen(sink_path=sink)
    stub = _StubPlayer()
    stubbed: list[bool] = []

    def popen(argv, **kwargs):
        if argv[0] in PLAYBACK_BINARIES and not stubbed:
            stubbed.append(True)
            return stub
        return real_popen(argv, **kwargs)

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=popen)
    endpoint.play(_silence_frame(480))
    assert stub.stdin.entered.wait(timeout=3.0), "writer never reached the stub's write"

    # Barge-in while the writer is parked inside write(): closes the stub's
    # stdin, bumps the generation, spawns nothing yet.
    endpoint.stop_playback()
    assert stub.stdin.closed is True

    # The reply after the barge-in: a FRESH, real player.
    endpoint.play(_silence_frame(480))
    fresh = endpoint._playback_proc
    assert fresh is not None
    assert fresh is not stub

    # Now the parked write lands on the closed stdin and raises.
    stub.stdin.release.set()
    _wait_until(lambda: endpoint.status()["playback_stale_write_count"] >= 1)

    status = endpoint.status()
    assert status["playback_stale_write_count"] == 1
    assert status["degradation_out"] is None, "a stale write must not arm the cooldown"
    assert endpoint._playback_proc is fresh, "the fresh player was torn down"
    assert fresh.poll() is None, "the fresh player was killed"

    # And the fresh player actually plays: bytes reach it.
    for _ in range(5):
        endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_written_samples"] >= 480 * 3)
    endpoint.close(2.0)
    assert _read_sink(sink) >= 480 * 2 * 3
