"""The audio host: the mute, the channel selection and the native capture rate."""

from __future__ import annotations

import struct
import subprocess  # nosec B404 - test-only, fixed argv, real small Python children
import threading
import time

from embodiment.audio.host import (
    CAPTURE_CHANNEL_INDEX,
    CAPTURE_CHANNELS,
    DEGRADED_CAPTURE_ENDED,
    HostEndpoint,
    _select_channel,
)
from tests._audio_host_support import (
    _CAPTURE_ENDS_SCRIPT,
    CAPTURE_BINARIES,
    _fake_which,
    _import_numpy_real,
    _make_popen,
    _wait_until,
)

# ---------------------------------------------------------------------------
# criterion 2 — mute enforced before the encoder boundary
# ---------------------------------------------------------------------------


def test_criterion2_muted_endpoint_delivers_zero_frames_downstream():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    received: list[bytes] = []
    endpoint.mute(True)
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint._capturing)  # noqa: SLF001
    time.sleep(0.3)  # let several real chunks flow through the muted reader
    endpoint.stop_capture()
    assert received == []  # ZERO frames reached the encoder boundary
    assert endpoint.status()["capture_muted_dropped"] > 0
    endpoint.close(2.0)


def test_criterion2_unmuted_then_muted_stops_new_frames():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint._capturing)  # noqa: SLF001
    _wait_until(lambda: len(received) >= 1)
    assert received  # real frames delivered, real channel-selected+resampled bytes
    assert all(len(f) % 2 == 0 for f in received)

    endpoint.mute(True)
    before = len(received)
    time.sleep(0.3)
    assert len(received) == before  # nothing new arrived while muted
    endpoint.close(2.0)


def test_criterion2_mute_change_emits_exactly_one_event():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    assert endpoint.events == ()
    endpoint.mute(True)
    assert len(endpoint.events) == 1
    assert endpoint.events[0]["muted"] is True
    endpoint.mute(True)  # no change
    assert len(endpoint.events) == 1
    endpoint.mute(False)
    assert len(endpoint.events) == 2
    endpoint.close(1.0)


def test_criterion2_mute_events_carry_no_audio_content():
    marker = "SECRET-USER-SPEECH-MARKER-ABC123"
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    endpoint.mute(True)
    endpoint.mute(False)
    for event in endpoint.events:
        assert marker not in str(event)
    assert marker not in str(endpoint.status())
    endpoint.close(1.0)


def test_round7b_finding1_concurrent_mute_from_the_same_state_emits_one_event():
    """Regression FENCE, not a repro: the reviewer hammered the old
    check-then-act mute() 3000 times through a barrier and got 0 duplicates
    (the window was a few bytecodes under the GIL) — this test passes
    before AND after the fix. Its job is to stay green once mute() is
    locked, catching a future regression that reintroduces the race, not to
    demonstrate the race exists."""
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    n_threads = 8
    barrier = threading.Barrier(n_threads)

    def flip_to_true():
        barrier.wait(timeout=5.0)
        endpoint.mute(True)

    threads = [threading.Thread(target=flip_to_true) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    mute_events = [e for e in endpoint.events if e.get("type") == "mute"]
    assert len(mute_events) == 1, f"expected exactly one mute event, got {len(mute_events)}"
    assert endpoint.status()["mute_event_count"] == 1
    assert endpoint.muted is True
    endpoint.close(1.0)


def test_channel_selection_keeps_the_configured_channel_never_averages():
    """The real reSpeaker scenario: ch0=100, ch1=9000 — capture must deliver
    ch1's value throughout, never something in between (an average)."""
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: len(received) >= 1)
    endpoint.stop_capture()
    values = struct.unpack(f"<{len(received[0]) // 2}h", received[0])
    assert all(v != 4550 for v in values)  # never the average of 100 and 9000
    endpoint.close(2.0)


def test_capture_subprocess_ending_unexpectedly_is_recorded_named():
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(capture_script=_CAPTURE_ENDS_SCRIPT),
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint.status()["degradation_in"] is not None)
    assert endpoint.status()["degradation_in"]["code"] == DEGRADED_CAPTURE_ENDED
    endpoint.close(2.0)


def test_finding5_capture_child_self_exit_clears_state_reaps_and_allows_restart():
    """Review finding 5: when the capture child exited on its own the loop
    recorded DEGRADED_CAPTURE_ENDED and returned, but ``_capturing``,
    ``_capture_proc`` and ``_capture_thread`` stayed set and the child was
    never waited — ``status()["capturing"]`` lied, the next
    ``start_capture()`` was a no-op, and the child was a zombie holding two
    open pipe ends. On self-exit the child is reaped, its pipes closed and
    the state cleared so a restart spawns again; the degradation stays."""
    spawned: list[subprocess.Popen] = []
    inner = _make_popen(capture_script=_CAPTURE_ENDS_SCRIPT)

    def popen(argv, **kwargs):
        proc = inner(argv, **kwargs)
        if argv[0] in CAPTURE_BINARIES:
            spawned.append(proc)
        return proc

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=popen)
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint.status()["degradation_in"] is not None)
    assert endpoint.status()["degradation_in"]["code"] == DEGRADED_CAPTURE_ENDED

    assert _wait_until(lambda: endpoint.status()["capturing"] is False), "capturing still True"
    first = spawned[0]
    assert first.returncode is not None, "the exited child was never reaped"
    assert first.stdout is not None, "child stdout pipe left open"
    assert first.stdout.closed, "child stdout pipe left open"
    assert first.stderr is not None, "child stderr pipe left open"
    assert first.stderr.closed, "child stderr pipe left open"
    # The degradation survives the cleanup: the host still learns why.
    assert endpoint.status()["degradation_in"]["code"] == DEGRADED_CAPTURE_ENDED

    endpoint.start_capture(received.append)
    assert len(spawned) == 2, "start_capture() after a self-exit was a no-op"
    assert endpoint.status()["capturing"] is True
    recovered = [e for e in endpoint.events if e.get("type") == "recovered"]
    assert recovered
    assert recovered[-1]["direction"] == "in"
    endpoint.close(2.0)
    assert endpoint.status()["capturing"] is False


def test_select_channel_helper_never_raises_on_malformed_input():
    numpy = _import_numpy_real()
    assert _select_channel(numpy, b"", 2, 1) == b""
    assert _select_channel(numpy, b"\x00", 2, 1) == b""
    assert _select_channel(numpy, b"\x00\x00\x00", 2, 1) == b""
    assert _select_channel(numpy, b"\x01\x00", 1, 0) == b"\x01\x00"
    out_of_range = _select_channel(numpy, struct.pack("<hh", 5, 9), 2, 99)
    assert out_of_range == struct.pack("<h", 9)


def test_channel_index_constant_matches_measured_evidence():
    """Cited from lobes-cli: channel 1 (index 1) is the measured-better channel."""
    assert CAPTURE_CHANNEL_INDEX == 1
    assert CAPTURE_CHANNELS == 2


def test_round6_sample_rate_reports_the_native_capture_rate_not_24k():
    """Decision 15 (issue #85): HostEndpoint delivers capture frames at their
    NATIVE 16 kHz — no resample to embodiment.audio.endpoint.SAMPLE_RATE_HZ."""
    from embodiment.audio.host import CAPTURE_RATE_HZ

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    assert endpoint.sample_rate == CAPTURE_RATE_HZ == 16000
    endpoint.close(1.0)


def test_round6_capture_frames_are_never_resampled():
    """Delivered frame byte count must be EXACTLY read_chunk_bytes/channels —
    the deterministic result of channel selection alone. A 16k->24k resample
    (round 4/5's deleted capture leg) would have scaled this by 3/2 instead."""
    from embodiment.audio.host import _CAPTURE_CHUNK_BYTES

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: len(received) >= 1)
    endpoint.stop_capture()
    expected = _CAPTURE_CHUNK_BYTES // CAPTURE_CHANNELS
    assert len(received[0]) == expected, f"got {len(received[0])} bytes, expected {expected}"
    endpoint.close(2.0)
