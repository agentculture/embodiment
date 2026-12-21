"""The audio host: the sink volume, the start failures and the device auto-detect."""

from __future__ import annotations

from embodiment.audio.host import (
    DEGRADED_DEVICE_UNRESOLVED,
    DEGRADED_OPEN,
    DEGRADED_PLAYBACK_QUIET,
    PLAYBACK_VOLUME_FLOOR,
    PLAYER_LATENCY_MS,
    HostEndpoint,
    _build_playback_argv,
)
from tests._audio_host_support import (
    PW_SINK_ID,
    _cards_file,
    _fake_which,
    _make_popen,
    _silence_frame,
    _wait_until,
)

# ---------------------------------------------------------------------------
# round 8: pipewire sink volume, read (never set) via wpctl
# ---------------------------------------------------------------------------


def test_round8_quiet_sink_volume_is_reported_and_recorded():
    """0.41 (the operator's own measured reading) -> degradation + the value."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output="Volume: 0.41\n"),
    )
    status = endpoint.status()
    assert status["playback_volume"] == 0.41
    assert status["playback_muted_by_system"] is False
    assert status["playback_quiet_count"] == 1
    quiet = [e for e in endpoint.events if e.get("code") == DEGRADED_PLAYBACK_QUIET]
    assert len(quiet) == 1
    assert quiet[0]["direction"] == "out"
    endpoint.close(2.0)


def test_round8_loud_sink_volume_is_reported_with_no_degradation():
    """1.0 -> no degradation."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output="Volume: 1.00\n"),
    )
    status = endpoint.status()
    assert status["playback_volume"] == 1.00
    assert status["playback_muted_by_system"] is False
    assert status["playback_quiet_count"] == 0
    assert [e for e in endpoint.events if e.get("code") == DEGRADED_PLAYBACK_QUIET] == []
    endpoint.close(2.0)


def test_round8_volume_at_the_floor_boundary_is_not_quiet_but_below_it_is():
    at_floor = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output=f"Volume: {PLAYBACK_VOLUME_FLOOR:.2f}\n"),
    )
    assert at_floor.status()["playback_quiet_count"] == 0
    at_floor.close(1.0)

    below_floor = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output=f"Volume: {PLAYBACK_VOLUME_FLOOR - 0.01:.2f}\n"),
    )
    assert below_floor.status()["playback_quiet_count"] == 1
    below_floor.close(1.0)


def test_round8_system_muted_sink_is_flagged_even_when_loud():
    """ "[MUTED]" -> flag (and a degradation: a muted sink is inaudible
    regardless of its stored volume number)."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output="Volume: 1.00 [MUTED]\n"),
    )
    status = endpoint.status()
    assert status["playback_volume"] == 1.00
    assert status["playback_muted_by_system"] is True
    assert status["playback_quiet_count"] == 1
    endpoint.close(2.0)


def test_round8_unparsable_wpctl_output_is_none_and_counted():
    """garbage -> None + counter, never raises."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output="not even close to the expected shape\n"),
    )
    status = endpoint.status()
    assert status["playback_volume"] is None
    assert status["playback_muted_by_system"] is None
    assert status["playback_volume_unparsable_count"] == 1
    assert status["playback_quiet_count"] == 0  # unmeasurable is not the same as quiet
    endpoint.close(2.0)


def test_round8_wpctl_binary_missing_is_none_and_counted_never_raises():
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_fail=True),
    )
    status = endpoint.status()
    assert status["playback_volume"] is None
    assert status["playback_volume_unparsable_count"] == 1
    endpoint.close(2.0)


def test_round8_no_wpctl_read_on_the_alsa_backend():
    """The alsa backend has no wpctl equivalent wired up this round — stays
    an honest None rather than a half-implemented amixer guess."""
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    status = endpoint.status()
    assert status["playback_volume"] is None
    assert status["playback_muted_by_system"] is None
    endpoint.close(1.0)


def test_round8_wpctl_is_queried_against_the_resolved_sink_id():
    calls: list[list[str]] = []
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(wpctl_output="Volume: 0.41\n", wpctl_argv=calls),
    )
    assert len(calls) == 1
    assert calls[0][:2] == ["wpctl", "get-volume"]
    assert calls[0][2] == str(PW_SINK_ID)
    endpoint.close(1.0)


# ---------------------------------------------------------------------------
# round 8 addendum: the player's own buffer, requested explicitly
# ---------------------------------------------------------------------------


def test_round8_addendum_pipewire_playback_argv_carries_the_latency_flag():
    argv = _build_playback_argv("pipewire", "the-sink-node", 24000, 1)
    assert "--latency" in argv
    assert argv[argv.index("--latency") + 1] == f"{PLAYER_LATENCY_MS}ms"


def test_round8_addendum_alsa_playback_argv_carries_the_buffer_time_flag():
    argv = _build_playback_argv("alsa", "1", 24000, 1)
    assert "--buffer-time" in argv
    assert argv[argv.index("--buffer-time") + 1] == str(PLAYER_LATENCY_MS * 1000)


def test_round8_addendum_playback_latency_ms_is_exposed_on_status():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    assert endpoint.status()["playback_latency_ms"] == PLAYER_LATENCY_MS
    endpoint.close(1.0)


def test_round8_addendum_actual_playback_spawn_uses_the_latency_flag():
    calls: list[list[str]] = []
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(playback_argv=calls),
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: len(calls) >= 1)
    assert "--latency" in calls[0]
    endpoint.close(2.0)


def test_criterion1_capture_subprocess_start_failure_is_recorded_never_raises():
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(fail_binaries=frozenset({"arecord"})),
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)  # must not raise
    assert endpoint.status()["degradation_in"]["code"] == DEGRADED_OPEN
    assert received == []
    endpoint.close(1.0)


def test_criterion1_playback_subprocess_start_failure_is_recorded_never_raises():
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(fail_binaries=frozenset({"aplay"})),
    )
    endpoint.play(_silence_frame())  # must not raise
    assert endpoint.status()["degradation_out"]["code"] == DEGRADED_OPEN
    endpoint.close(1.0)


def test_criterion1_status_never_raises_before_or_after_close():
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    endpoint.status()
    endpoint.close(1.0)
    endpoint.status()
    endpoint.close(1.0)  # idempotent
    endpoint.mute(True)
    endpoint.play(_silence_frame())
    endpoint.start_capture(lambda _f: None)


def test_device_zero_candidates_falls_back_to_default_not_a_fault(tmp_path):
    cards = _cards_file(tmp_path, " 0 [Generic]: HDA-Intel - HD-Audio Generic\n")
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(), cards_path=cards
    )
    assert endpoint.status()["degradation"] is None
    assert endpoint.status()["device"] is None
    endpoint.close(1.0)


def test_device_one_candidate_resolves_by_card_number(tmp_path):
    cards = _cards_file(
        tmp_path,
        " 0 [Generic]: HDA-Intel - HD-Audio Generic\n"
        " 1 [Array]: USB-Audio - reSpeaker XVF3800 4-Mic Array\n",
    )
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(), cards_path=cards
    )
    assert endpoint.status()["device"] == "1"
    assert endpoint.status()["degradation"] is None
    endpoint.close(1.0)


def test_device_ambiguous_candidates_is_a_recorded_degradation_naming_the_count(tmp_path):
    cards = _cards_file(
        tmp_path,
        " 1 [ArrayA]: USB-Audio - reSpeaker XVF3800 4-Mic Array\n"
        " 2 [ArrayB]: USB-Audio - reSpeaker XVF3800 4-Mic Array\n",
    )
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(), cards_path=cards
    )
    status = endpoint.status()
    assert status["degradation"]["code"] == DEGRADED_DEVICE_UNRESOLVED
    assert "2 candidate" in status["degradation"]["reason"]
    assert status["device"] is None
    endpoint.close(1.0)


def test_device_missing_cards_file_falls_back_to_default_never_raises(tmp_path):
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}),
        popen=_make_popen(),
        cards_path=tmp_path / "does-not-exist",
    )
    assert endpoint.status()["degradation"] is None
    assert endpoint.status()["device"] is None
    endpoint.close(1.0)


def test_device_explicit_override_skips_auto_detect(tmp_path):
    cards = _cards_file(tmp_path, " 1 [Array]: USB-Audio - reSpeaker XVF3800 4-Mic Array\n")
    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(), cards_path=cards, device="7"
    )
    assert endpoint.status()["device"] == "7"
    endpoint.close(1.0)
