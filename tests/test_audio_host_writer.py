"""The audio host: the writer's pacing after an idle gap, the voice trace and the child env."""

from __future__ import annotations

import threading
import time

from embodiment.audio.host import HostEndpoint
from tests._audio_host_support import (
    CAPTURE_BINARIES,
    PLAYBACK_BINARIES,
    _fake_which,
    _make_popen,
    _silence_frame,
    _wait_until,
)
from tests._audio_host_support_clients import _StubPlayer

# ---------------------------------------------------------------------------
# voice-pace-stalled diagnosis (2026-09-22): the writer's pacing clock must
# measure audio, not wall time since the player was spawned
# ---------------------------------------------------------------------------


class _RecordingStdin:
    """A player stdin that never blocks and never fails: it only records how
    many bytes reached it and when. Stands in for a pipe whose reader (the
    real player) keeps up — the 64 KiB kernel pipe absorbs a whole short
    sentence without a single blocking write."""

    def __init__(self) -> None:
        self.total = 0
        self.arrivals: list[tuple[float, int]] = []
        self.closed = False
        self._lock = threading.Lock()

    def write(self, data: bytes) -> int:
        with self._lock:
            self.total += len(data)
            self.arrivals.append((time.monotonic(), len(data)))
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def _recording_player_endpoint() -> tuple[HostEndpoint, _RecordingStdin]:
    stub = _StubPlayer()
    stub.stdin = _RecordingStdin()  # type: ignore[assignment]
    real_popen = _make_popen()

    def popen(argv, **kwargs):
        if argv[0] in PLAYBACK_BINARIES:
            return stub
        return real_popen(argv, **kwargs)

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=popen)
    return endpoint, stub.stdin  # type: ignore[return-value]


_BYTES_PER_S = 24_000 * 2  # PLAYBACK_RATE_HZ * SAMPLE_WIDTH_BYTES


def test_writer_paces_a_reply_that_follows_an_idle_gap():
    """Diagnosed from the live daemon's own ledger (2026-09-22): every
    ``voice-pace-stalled`` record that held a whole sentence (59-279 kB)
    followed a reply that arrived after the player had sat idle. The writer
    anchored its pacing clock when the player was SPAWNED and never moved
    it, so after an idle gap of G seconds it believed it was G seconds
    BEHIND real time and wrote up to G seconds of the new reply into the
    pipe at once — ``playing`` flipped False within milliseconds of
    ``play()`` while the player still held over a second of unsounded audio.
    The voice's pacing loop (which polls ``playing``) then saw a reply that
    "never reported playing" and, after its stall bound, dropped the whole
    trace; the daemon's barge-in (which also reads ``playing``) had nothing
    to stop. The clock must measure audio written since the stream last had
    audio — never wall time since spawn."""
    endpoint, stdin = _recording_player_endpoint()
    try:
        # A short first reply, fully written, then the player sits idle.
        endpoint.play(_silence_frame(1_200))  # 50 ms
        assert _wait_until(lambda: stdin.total >= 2_400)
        assert _wait_until(lambda: not endpoint.playing)
        time.sleep(1.0)  # the idle gap, longer than the reply that follows

        # A one-second reply after the gap.
        reply = _silence_frame(24_000)
        endpoint.play(reply)
        time.sleep(0.15)
        written = stdin.total - 2_400
        # Paced: after 150 ms at most ~150 ms + the 60 ms lead may be written.
        assert written < len(reply) // 2, f"{written} of {len(reply)} bytes written in 150 ms"
        assert endpoint.playing is True, "playing went False with most of the reply unsounded"
    finally:
        endpoint.close(2.0)


def test_writer_does_not_owe_the_pipe_the_idle_time_between_sentences():
    """The same clock, one reply: a second sentence whose synthesis took
    longer than the first sentence's playback must be paced from ITS
    arrival, not dumped to repay the gap."""
    endpoint, stdin = _recording_player_endpoint()
    try:
        endpoint.play(_silence_frame(2_400))  # 100 ms, sentence one
        assert _wait_until(lambda: stdin.total >= 4_800)
        time.sleep(0.6)  # sentence two's synthesis outlasts sentence one's sound
        endpoint.play(_silence_frame(12_000))  # 500 ms, sentence two
        time.sleep(0.1)
        written = stdin.total - 4_800
        assert written < 12_000, f"{written} of 24000 bytes written in 100 ms"
        assert endpoint.playing is True
    finally:
        endpoint.close(2.0)


def test_voice_trace_survives_a_reply_after_an_idle_gap():
    """End to end through :class:`embodiment.voice.Voice`: a reply spoken
    after the player idled is traced to the end and never recorded as
    ``voice-pace-stalled`` — the record the live ledger filled with today.
    ``speech_deadline`` is shrunk so the stall bound is its 2 s floor and the
    base's failure surfaces within the test's own wait (the base drops
    19200 of the sentence's 24000 bytes).

    Known and NOT pinned here — a separate, smaller defect the same ledger
    shows as 5-9 kB records: ``playing`` reads False the moment the LAST
    slice is written, :data:`_PACE_LEAD_S` (60 ms) before it sounds, and the
    voice's own pacing thread drifts a few percent behind the writer, so a
    tail of ~80-190 ms can be left in the trace buffer after any quiet reply
    and recorded as a stall later. That tail has reached the player; this
    test therefore asserts that no stall holds a material share of the
    sentence, not that no tail is ever recorded."""
    from embodiment.voice import VOICE_PACE_STALLED, Voice, VoiceConfig

    endpoint, stdin = _recording_player_endpoint()
    sentence_two = _silence_frame(12_000)  # 500 ms
    pcm_by_sentence = {"one.": _silence_frame(1_200), "two.": sentence_two}
    voice = Voice(
        endpoint=endpoint,
        synthesize=lambda sentence, config: pcm_by_sentence[sentence],
        config=VoiceConfig(speech_deadline=0.1),
    )
    try:
        assert voice.speak("one.").sentences_queued == 1
        assert _wait_until(lambda: stdin.total >= 2_400)
        assert _wait_until(lambda: not endpoint.playing)
        time.sleep(0.8)  # idle longer than sentence two's 500 ms

        assert voice.speak("two.").sentences_queued == 1
        # Past the 2 s stall floor (100 ticks of 20 ms) plus the 500 ms of audio.
        time.sleep(3.0)
        reasons = [d.reason for d in voice.degradations if d.code == VOICE_PACE_STALLED]
        dropped = [int(reason.split()[1]) for reason in reasons]
        assert all(n < len(sentence_two) // 4 for n in dropped), f"stalled: {reasons}"
        assert voice.queued_not_traced * 2 < len(sentence_two) // 4
    finally:
        voice.close(2.0)
        endpoint.close(2.0)


# ---------------------------------------------------------------------------
# gwenlib t4: no key reaches an audio child's environment
# ---------------------------------------------------------------------------


def test_every_spawn_gets_an_env_without_keys_but_with_the_runtime_dir(monkeypatch):
    secrets = {
        "EMBODIMENT_GATEWAY_KEY": "g",
        "EMBODIMENT_LIBRARY_KEY": "l",
        "SOME_API_KEY": "k",
        "SOME_TOKEN": "t",
        "SOME_SECRET": "s",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("PIPEWIRE_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("HOME", "/home/someone")
    seen: list[tuple[str, dict | None]] = []
    inner = _make_popen(wpctl_output="Volume: 1.00\n")

    def popen(argv, **kwargs):
        seen.append((argv[0], kwargs.get("env")))
        # the real child needs no env here; run the fake with the host's own
        kwargs = {k: v for k, v in kwargs.items() if k != "env"}
        return inner(argv, **kwargs)

    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}), popen=popen
    )
    endpoint.start_capture(lambda frame: None)
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    endpoint.close(2.0)

    binaries = {name for name, _ in seen}
    assert {"pw-dump", "wpctl"} <= binaries
    assert binaries & CAPTURE_BINARIES
    assert binaries & PLAYBACK_BINARIES
    for name, env in seen:
        assert env is not None, name
        for secret in secrets:
            assert secret not in env, (name, secret)
        assert env["XDG_RUNTIME_DIR"] == "/run/user/1000", name
        assert env["PIPEWIRE_RUNTIME_DIR"] == "/run/user/1000", name
        assert env["HOME"] == "/home/someone", name
        assert "PATH" in env, name


def test_child_env_drops_by_suffix_and_keeps_the_rest():
    from embodiment.audio.host import _child_env

    env = _child_env(
        {
            "PATH": "/bin",
            "A_KEY": "1",
            "B_TOKEN": "2",
            "C_SECRET": "3",
            "a_key": "4",
            "KEYBOARD": "5",
        }
    )
    assert env == {"PATH": "/bin", "KEYBOARD": "5"}
