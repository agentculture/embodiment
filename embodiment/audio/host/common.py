"""Constants and degradation codes of the host endpoint.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Round 8 addendum — barge-in "isn't perfect": pw-play's own 100 ms buffer
--------------------------------------------------------------------------
The operator reported Gwen sounding briefly after a barge-in. Measured
(``pw-play --help``, ``pw-dump``'s ``node.latency``): pw-play defaults to a
100 ms internal buffer, on top of this module's own :data:`_PACE_LEAD_S`
(previously 100 ms), on top of the server VAD's own onset (~32-100 ms, not
this module's). Two changes, both requesting less buffering rather than
detecting an actual underrun (this module still cannot see one — see below):
:data:`PLAYER_LATENCY_MS` (40 ms) is now passed explicitly to the player
(``pw-play --latency``/``aplay --buffer-time``, see :func:`_build_playback_argv`),
and :data:`_PACE_LEAD_S` is lowered to 60 ms. Exposed as
``status()['playback_latency_ms']``. This module still cannot observe an
actual underrun directly — ``pw-play`` prints nothing on one — so an xrun
would only ever surface here as :data:`DEGRADED_WRITE_FAILED`/EPIPE, same as
any other dead-player fault; if a future round adds real xrun detection, tune
:data:`PLAYER_LATENCY_MS` back up rather than trusting silence as evidence of
none. **Not yet measured against real hardware** — the coordinator's own
before/after probe (play a tone, call `stop_playback()` mid-reply, time until
the array's own capture RMS drops back to quiet) is explicitly deferred until
the coordinator gives the word; only the argv/constant change and its unit
test are in this round.

"""

from __future__ import annotations

import re

from embodiment.audio.endpoint import SAMPLE_RATE_HZ, SAMPLE_WIDTH_BYTES

#: Neither pipewire's nor ALSA's command-line tools are on PATH.
DEGRADED_NO_BACKEND = "audio-host-no-backend"


#: Auto-detecting the reSpeaker by name matched more than one candidate.
DEGRADED_DEVICE_UNRESOLVED = "audio-host-device-unresolved"


#: The capture or playback subprocess could not be started (tracked per direction).
DEGRADED_OPEN = "audio-host-open-failed"


#: A write to the playback subprocess's stdin raised — it died mid-reply.
DEGRADED_WRITE_FAILED = "audio-host-write-failed"


#: The capture subprocess exited (EOF) without stop_capture() asking it to.
DEGRADED_CAPTURE_ENDED = "audio-host-capture-ended"


#: A play() chunk was refused because the playback buffer is full.
DEGRADED_PLAYBACK_OVERFLOW = "audio-host-playback-overflow"


#: Round 7 (BLOCKER): the started stream verifiably linked to a DIFFERENT
#: pipewire node than the one this module resolved and asked for — the
#: round 7 defect itself (Gwen's reply came out of the HDMI monitor, not the
#: reSpeaker, because an unresolvable `--target` silently falls back to the
#: pipewire default sink/source).
DEGRADED_DEVICE_MISMATCH = "audio-host-device-mismatch"


#: `pw-dump` is missing or its output could not be parsed as JSON — this
#: module refuses to pass an unverifiable target to pw-play/pw-record and
#: either falls back to the alsa backend (if available) or, if not, treats
#: this as a construction-time fault (see `_resolve_pipewire_targets`).
DEGRADED_PIPEWIRE_UNAVAILABLE = "audio-host-pipewire-unavailable"


#: Fixed capture request, regardless of the device's own native rate — the
#: reSpeaker XVF3800 refuses anything else (measured, round 3b); ALSA's
#: ``plughw:``/pipewire perform the conversion for any device that needs one.
#: Since decision 15 (round 6), this is ALSO the rate frames are delivered to
#: ``on_frame`` at — see :attr:`HostEndpoint.sample_rate` — with no resample
#: to :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ` in between.
CAPTURE_RATE_HZ = 16000


#: Always request 2 channels: this module selects ONE (see
#: :data:`CAPTURE_CHANNEL_INDEX`), never averages. A device with only one
#: channel still gets a mono request via ``plughw:``'s own upmix; this
#: module's own select-channel step degrades harmlessly on mono input
#: (``_select_channel`` is a passthrough when ``channels <= 1``).
CAPTURE_CHANNELS = 2


#: Which of the (up to) 2 requested channels this module keeps. Cited from
#: ``lobes-cli``'s own measured evidence: channel 1 carries less echo
#: residual and scored the lower WER on this exact hardware; a downmix would
#: mix the worse channel's residual back in.
CAPTURE_CHANNEL_INDEX = 1


#: The fixed wire contract rate — matches
#: :data:`embodiment.audio.endpoint.SAMPLE_RATE_HZ`. ALSA/pipewire resample
#: DOWN to whatever the device wants; this module no longer owns that leg.
PLAYBACK_RATE_HZ = SAMPLE_RATE_HZ


PLAYBACK_CHANNELS = 1


#: How long close()'s GRACEFUL playback teardown waits for SIGTERM before
#: sending SIGKILL. NOT used by stop_playback() (round 5) — a barge-in kills
#: at once (see :data:`_BARGE_IN_KILL_TIMEOUT_S`); a player process is
#: disposable and the next play() simply respawns one.
_TERMINATE_TIMEOUT_S = 3.0


#: How many SECONDS of audio the playback buffer holds before a NEW `play()`
#: chunk is refused (round 2 finding 1, unchanged) — sized in seconds, not
#: bytes or chunk count.
_PLAYBACK_BUFFER_SECONDS = 120.0


#: Capture reader chunk size: ~20 ms at the fixed capture rate/channel count.
_CAPTURE_CHUNK_BYTES = int(CAPTURE_RATE_HZ * 0.02) * CAPTURE_CHANNELS * SAMPLE_WIDTH_BYTES


#: How long a reader/writer thread waits on an idle queue before re-checking
#: its stop signal. Bounds shutdown latency without busy-waiting.
_POLL_INTERVAL_S = 0.1


#: Round 5: the writer paces itself against a monotonic clock in slices this
#: size, rather than dumping a whole `play()` chunk into the pipe/player at
#: once — round 4's own probe measured a 3 s reply written to pw-play's
#: stdin within 0.3 s, meaning `stop_playback()` had nothing left in the
#: FIFO to discard and had to fall back to killing a process that already
#: had ~2.7 s of audio queued past what the OS/player could possibly have
#: sounded yet.
_WRITE_SLICE_MS = 20


#: How far AHEAD of real playback time the writer is allowed to stay written
#: into the pipe/player before pausing (round 5). A judgement call, stated
#: because it is one: large enough that the player's own internal buffering
#: never underruns between writer wake-ups (a stall is audible as a click or
#: gap — the failure mode a lead protects against), small enough that a
#: barge-in's kill only has to discard/lose about this much already-written-
#: but-not-yet-sounding audio, keeping `stop_playback()` well under the
#: 200 ms barge-in bound the voice works to. Round 8 addendum: the operator
#: measured Gwen sounding briefly after a barge-in — pw-play's OWN default
#: node latency (100 ms) plus this 100 ms pacing lead plus the server VAD's
#: own onset (~32-100 ms, not this module's to shrink) summed to ~200 ms of
#: audible overshoot. Lowered to 60 ms here, alongside
#: :data:`PLAYER_LATENCY_MS` shrinking the player's own buffer — still
#: documented, still unmeasured on a real barge-in until the coordinator's
#: probe runs (see the module docstring's round 8 addendum).
_PACE_LEAD_S = 0.06


#: Round 8 addendum — the player's OWN internal buffer, requested explicitly
#: rather than left at pw-play's 100 ms default. The array's sink runs a
#: 1024/48000 quantum, ~21 ms; 40 ms leaves roughly two quanta of headroom
#: against an underrun while roughly halving the worst-case barge-in
#: overshoot pw-play's default contributed. Passed to pw-play as
#: ``--latency <PLAYER_LATENCY_MS>ms``; the alsa backend's closest equivalent
#: is ``aplay --buffer-time=<PLAYER_LATENCY_MS * 1000>`` (aplay's
#: ``--buffer-time`` is in MICROSECONDS, not ms — the conversion happens once,
#: here, never re-derived at each call site).
PLAYER_LATENCY_MS = 40


#: How long stop_playback() waits for SIGKILL to land before giving up and
#: reporting the process as not-confirmed-dead (round 5). Bounds
#: stop_playback() itself, not just the audio's own cutoff — SIGKILL cannot
#: be ignored by the child, so this is a wait for the OS to reap it, not a
#: grace period the child gets to use.
_BARGE_IN_KILL_TIMEOUT_S = 0.15


#: How long the capture thread waits to reap a child that ended ON ITS OWN
#: (review finding 5, PR #87). The child has already closed stdout by then,
#: so the wait is normally instant; the bound only keeps this module's own
#: thread from hanging on a child that lingers after EOF.
_SELF_EXIT_REAP_TIMEOUT_S = 0.5


#: Round 3 finding 1's cooldown, unchanged in shape, now guarding a process
#: spawn instead of a PortAudio open: 2 s doubling to a 30 s cap.
_OPEN_COOLDOWN_BASE_S = 2.0


_OPEN_COOLDOWN_MAX_S = 30.0


#: How many events (mute changes, per-direction recovery) this module keeps
#: in the retained log before evicting the oldest (round 2 finding 6a). The
#: EXACT count of genuine mute transitions is tracked separately and never
#: capped — only the detailed per-event log has a memory bound.
_MAX_RETAINED_EVENTS = 1000


#: How long a single `pw-dump` invocation is allowed to run before this
#: module gives up on it (round 7). A judgement call: `pw-dump` is a local
#: IPC query, not a network call — a few seconds is generous headroom for a
#: busy box, well short of blocking a caller indefinitely.
_PW_DUMP_TIMEOUT_S = 5.0


#: Round 7's link-verification retry budget: pipewire's own routing takes a
#: moment after a stream is created, so a single immediate `pw-dump` can
#: read the link before it exists. Polled every `_PW_VERIFY_POLL_S` up to
#: `_PW_VERIFY_TOTAL_S` total before a still-missing link is treated as a
#: genuine mismatch rather than a race.
_PW_VERIFY_TOTAL_S = 0.3


_PW_VERIFY_POLL_S = 0.05


#: Round 8 — the operator's ears found Gwen "very very silent": the array's
#: pipewire SINK sat at volume 0.41 while HDMI sat at 0.97, and nothing in
#: `status()` said so. A presence that speaks at 41% looks attentive and is
#: not (C3). Cited from ``shabbos-goy``'s ``audio/pipewire.py`` ("capture,
#: playback, own volume") — cite, don't import: that module owns its volume
#: through `wpctl`; this one only ever READS it. Below this floor, or when
#: the sink reports itself system-muted, this module records
#: `DEGRADED_PLAYBACK_QUIET` — it never changes the volume itself; that stays
#: the operator's mixer (a later, explicit config knob may act on it).
PLAYBACK_VOLUME_FLOOR = 0.7


#: The pipewire sink this module resolved is quiet or system-muted — read via
#: `wpctl get-volume`, recorded once per attach (mapped today to the single
#: construction-time pipewire-target resolution, since `attach()` itself does
#: not currently retrigger resolution).
DEGRADED_PLAYBACK_QUIET = "audio-host-playback-quiet"


#: `wpctl get-volume` is a local IPC query like `pw-dump`; the same generous,
#: bounded budget applies.
_WPCTL_TIMEOUT_S = 5.0


#: Round 8's "Volume: 0.41" / "Volume: 1.00 [MUTED]" line, tolerant of any
#: amount of internal whitespace and independent of the MUTED suffix's
#: presence.
#: ``re.ASCII`` is not decoration: without it ``\d`` matches every Unicode
#: decimal (Devanagari, Arabic-Indic, …), and a volume line is ASCII digits
#: or it is not a volume line.
_WPCTL_VOLUME_RE = re.compile(r"Volume:\s*(\d*\.?\d+)", re.ASCII)
