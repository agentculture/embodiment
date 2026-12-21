"""Tests for embodiment.audio.host — the subprocess-driven AudioEndpoint (round 4, d4).

No real ``pw-record``/``pw-play``/``arecord``/``aplay`` is ever required:
every test injects a fake ``which`` (PATH lookup) and a fake ``popen`` that
substitutes a REAL small Python child process (``sys.executable -c ...``)
for whatever binary HostEndpoint asked for — never a mock — so pipes, EOF,
BrokenPipeError and kill are exercised for real, per the round 4 brief.

Covers plan task t7's three acceptance criteria (now at a process boundary):
  1. no-voice, never a raise (test_criterion1_*)
  2. mute enforced before the encoder boundary, one event per change
     (test_criterion2_*)
  3. import-graph: turn/daemon import the protocol only (test_criterion3_*)
"""

from __future__ import annotations

import json
import time

from embodiment.audio.host import (
    DEGRADED_DEVICE_MISMATCH,
    DEGRADED_DEVICE_UNRESOLVED,
    DEGRADED_NO_BACKEND,
    DEGRADED_PIPEWIRE_UNAVAILABLE,
    HostEndpoint,
)
from tests._audio_host_support import (
    PW_HDMI_DEVICE_ID,
    PW_HDMI_SINK_ID,
    FakePwDumpState,
    _cards_file,
    _fake_which,
    _make_popen,
    _pw_device_nodes,
    _silence_frame,
    _wait_until,
)

# ---------------------------------------------------------------------------
# criterion 1 — no-voice, never a raise
# ---------------------------------------------------------------------------


def test_criterion1_no_backend_binaries_on_path_is_recorded_and_never_raises():
    endpoint = HostEndpoint(which=_fake_which(set()), popen=_make_popen())
    status = endpoint.status()
    assert status["degradation"]["code"] == DEGRADED_NO_BACKEND

    received: list[bytes] = []
    endpoint.start_capture(received.append)  # must not raise
    endpoint.play(_silence_frame())  # must not raise
    endpoint.attach()
    endpoint.detach()
    endpoint.close(1.0)
    assert received == []


def test_criterion1_pipewire_preferred_when_both_backends_present():
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}), popen=_make_popen()
    )
    assert endpoint.status()["backend"] == "pipewire"
    endpoint.close(1.0)


def test_criterion1_alsa_used_when_only_alsa_binaries_present():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    assert endpoint.status()["backend"] == "alsa"
    endpoint.close(1.0)


# ---------------------------------------------------------------------------
# round 7 (BLOCKER): pipewire target resolution + verify-don't-trust
# ---------------------------------------------------------------------------


def test_round7_playback_targets_the_arrays_node_name_not_a_card_index():
    """The exact defect: --target must be a resolved pipewire node.name,
    never an ALSA card index (an unresolvable index silently falls back to
    the system default sink — how a reply ended up on the HDMI monitor)."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(),
        device="XVF3800",
    )
    assert endpoint.status()["backend"] == "pipewire"
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    assert endpoint.status()["playback_target_verified"] is True
    assert endpoint.status()["degradation_out"] is None
    endpoint.close(2.0)


def test_round7_auto_detected_alsa_card_number_is_never_used_as_a_pipewire_needle(tmp_path):
    """An auto-detected card index (e.g. "1") is a terrible pipewire
    node.name substring — it can match an UNRELATED node by accident (a
    digit inside some other device's name/path). Auto-detect must always
    fall back to the fixed "XVF3800" needle for pipewire, never the ALSA
    card number it found. Uses a cards fixture so this does not depend on
    the real box's own /proc/asound/cards content."""
    cards = _cards_file(tmp_path, " 1 [Array]: USB-Audio - reSpeaker XVF3800 4-Mic Array\n")
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(),
        cards_path=cards,
    )
    assert endpoint._device == "1"  # noqa: SLF001 - auto-detected card number
    assert endpoint.status()["degradation"] is None  # resolved via "XVF3800", not "1"
    endpoint.close(2.0)


def test_round7_resolution_ignores_which_sink_is_the_pipewire_default():
    """wpctl status on the real box: the HDMI is the DEFAULT sink, the array
    is not. Resolution must match by NAME, never by default-ness."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}), popen=_make_popen()
    )
    assert endpoint.status()["degradation"] is None
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    assert endpoint.status()["playback_target_verified"] is True
    endpoint.close(2.0)


def test_round7_playback_mismatch_is_named_counted_and_kills_the_stream():
    """A fixture where the stream links to the HDMI sink instead of the
    array — the exact live scenario — must be caught, not trusted."""
    state = FakePwDumpState(default_link_playback=PW_HDMI_SINK_ID)
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)

    status = endpoint.status()
    assert status["playback_target_verified"] is False
    assert status["degradation_out"]["code"] == DEGRADED_DEVICE_MISMATCH
    assert status["playback_target_mismatch_count"] == 1
    assert status["playing"] is False  # killed at once, never left sounding
    endpoint.close(2.0)


def test_round7_playback_never_links_within_the_verify_budget_is_a_mismatch():
    """A link that never appears (a race, or a genuinely failed route) must
    time out to a mismatch, not hang or silently pass."""
    state = FakePwDumpState(default_link_playback=None)
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    t0 = time.perf_counter()
    endpoint.play(_silence_frame(480))
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0  # bounded by the verify budget, not indefinite
    assert endpoint.status()["playback_target_verified"] is False
    assert endpoint.status()["degradation_out"]["code"] == DEGRADED_DEVICE_MISMATCH
    endpoint.close(2.0)


def test_round7_capture_mismatch_is_named_and_counted():
    state = FakePwDumpState(default_link_capture=PW_HDMI_SINK_ID)  # any wrong id
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint.status()["capture_target_verified"] is not None)

    status = endpoint.status()
    assert status["capture_target_verified"] is False
    assert status["degradation_in"]["code"] == DEGRADED_DEVICE_MISMATCH
    assert status["capture_target_mismatch_count"] == 1
    endpoint.close(2.0)


def test_round7_capture_verified_on_the_happy_path():
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}), popen=_make_popen()
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint.status()["capture_target_verified"] is not None)
    assert endpoint.status()["capture_target_verified"] is True
    assert endpoint.status()["degradation_in"] is None
    endpoint.close(2.0)


def test_round7_pw_dump_missing_falls_back_to_alsa_when_available():
    state = FakePwDumpState(resolvable=False)
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    assert endpoint.status()["backend"] == "alsa"
    assert endpoint.status()["degradation"] is None
    degraded = [e for e in endpoint.events if e.get("code") == DEGRADED_PIPEWIRE_UNAVAILABLE]
    assert len(degraded) == 1
    endpoint.close(2.0)


def test_round7_pw_dump_missing_with_no_alsa_fallback_is_a_construction_fault():
    state = FakePwDumpState(resolvable=False)
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play"}),  # no arecord/aplay
        popen=_make_popen(pw_state=state),
    )
    assert endpoint.status()["degradation"]["code"] == DEGRADED_PIPEWIRE_UNAVAILABLE
    received: list[bytes] = []
    endpoint.start_capture(received.append)  # never raises
    endpoint.play(_silence_frame())  # never raises
    endpoint.close(1.0)


def test_round7_resolution_matches_by_device_serial():
    """The operator's configured device may be a serial rather than a name."""

    def dump_with_serial() -> list[dict]:
        objs = _pw_device_nodes()
        objs[0]["info"]["props"]["device.serial"] = "usb-Seeed_Studio_reSpeaker_XVF3800_114993"
        objs[1]["info"]["props"]["device.serial"] = "usb-Seeed_Studio_reSpeaker_XVF3800_114993"
        return objs

    class SerialState(FakePwDumpState):
        def dump_json(self):
            if not self.resolvable:
                return None
            objs = dump_with_serial()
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

    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=SerialState()),
        device="114993",
    )
    assert endpoint.status()["degradation"] is None
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    assert endpoint.status()["playback_target_verified"] is True
    endpoint.close(2.0)


def test_round7_split_device_sink_and_source_different_devices_is_unresolved():
    def broken_device_nodes() -> list[dict]:
        objs = _pw_device_nodes()
        objs[1]["info"]["props"]["device.id"] = PW_HDMI_DEVICE_ID  # source claims the OTHER device
        return objs

    class SplitState(FakePwDumpState):
        def dump_json(self):
            return json.dumps(broken_device_nodes()).encode("utf-8")

    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=SplitState()),
    )
    assert endpoint.status()["degradation"]["code"] == DEGRADED_DEVICE_UNRESOLVED
    endpoint.close(2.0)
