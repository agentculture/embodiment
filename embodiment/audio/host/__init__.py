"""The host loudspeaker/microphone :class:`~embodiment.audio.endpoint.AudioEndpoint`.

Plan task ``t7``, round 4. **Deviation d4 (operator decision):**
``sounddevice``/PortAudio is WITHDRAWN. This module now drives the
microphone and speaker as SUBPROCESSES — ``pw-record``/``pw-play``
(pipewire) or ``arecord``/``aplay`` (ALSA) — the same shape
``../lobes-cli/scripts/realtime-he-accept.py`` and
``../shabbos-goy/shabbos_goy/audio/pipewire.py`` already run in production
against the SAME hardware (the Seeed reSpeaker XVF3800 4-mic array). This is
a rewrite, not a patch: rounds 1-3's sounddevice-specific mechanics (open
retries, ``Raw*Stream``, per-direction stream objects) are gone, but their
LESSONS carry over unchanged and are re-applied against a process boundary
instead of a PortAudio one — named below wherever a round 1-3 finding
recurs in the new shape.

Cited, not imported (both sibling repos are read-only references; this
package still does not depend on either): ``select_channel`` (channel
selection never averages), the capture/playback ``argv`` shapes, and the
mic/speaker device-pairing discipline are the SAME functions, same
reasoning, as ``lobes-cli/scripts/realtime-he-accept.py``'s functions of the
same name (``select_channel``, ``build_capture_argv``,
``build_playback_argv``, ``validate_device_pair``/``DeviceMismatchError``).

The reference shape this module matches
------------------------------------------
Both sibling projects already answered "how does this exact device talk to
Linux": 2-channel capture at a FIXED 16 kHz (the reSpeaker refuses 24 kHz and
48 kHz on both directions — measured, round 3b), channel 1 selected (never a
downmix — the array's own measured evidence is that channel 1 carries less
echo residual and scores the lower WER), and playback at 24 kHz mono with
ALSA's ``plughw:`` layer (or pipewire) doing the down-conversion to whatever
the hardware wants. This module keeps that shape exactly:

- **Capture** always requests :data:`CAPTURE_RATE_HZ` (16000) /
  :data:`CAPTURE_CHANNELS` (2) from the subprocess, regardless of what the
  underlying device natively wants — ``plughw:``/pipewire do that
  conversion, the same way they already do for both sibling projects. What
  THIS module still owns is the channel selection
  (:func:`_select_channel`, cited from lobes-cli, reused unchanged).
- **Playback** always writes :data:`PLAYBACK_RATE_HZ` (24000, the fixed
  contract rate) / mono to the subprocess's stdin — ALSA/pipewire resample
  DOWN as needed, so this module has never owned a 24k -> 16k output
  resampler (round 3b built one; round 4 deleted it outright rather than
  leave a resampler nobody's code path reached).

**Round 6 — decision 15 (operator, issue #85), superseding the original
"resample to 24 kHz in Python" instruction, together with d4:** the ears now
send the device's NATIVE 16 kHz straight to the gateway — ``../shabbos-goy``
already runs this exact array this way, daily, validated by the operator —
rather than this module resampling capture up to the package's historical
24 kHz wire contract. Concretely: :meth:`HostEndpoint._capture_loop` delivers
:data:`CAPTURE_RATE_HZ` frames AS READ (channel-selected, never resampled);
the round 2/3/3b capture resampler (``Resampler``, its windowed-sinc
FIR/polyphase machinery, and their tests) is DELETED, not merely unused —
nothing in this module calls it any more, and a resampler nobody's code path
reaches is a resampler nobody's tests protect. A reference copy of the
polyphase design is kept in this task's own delivery notes/scratchpad, not
in this module. Callers that need to know the rate they are being handed
read :attr:`HostEndpoint.sample_rate` (part of
:class:`~embodiment.audio.endpoint.AudioEndpoint` since this decision) rather
than assuming :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ` — the daemon
passes it to the realtime session as ``input_sample_rate``.

Where the rest of the design record lives
-----------------------------------------
Each later section moved to the module whose code it describes: the pipewire
node lookups (rounds 7, 9 and 10) in :mod:`embodiment.audio.host.pw`, the
volume floor (round 8) in :mod:`embodiment.audio.host.pipewire`, the barge-in
timing constants in :mod:`embodiment.audio.host.common`, "No voice, never a
raise" in :mod:`embodiment.audio.host.status`, the playback buffering and the
barge-in cut in :mod:`embodiment.audio.host.playback`, pacing (round 5) in
:mod:`embodiment.audio.host.writer`, mute in :mod:`embodiment.audio.host.capture`,
threads in :mod:`embodiment.audio.host.lifecycle` and exit codes and stderr in
:mod:`embodiment.audio.host.proc`. This module is the facade: it re-exports
every name that used to live here and assembles :class:`HostEndpoint` from the
mixins of those modules.
"""

from __future__ import annotations

import subprocess  # nosec B404 - fixed argv, shell=False, no user input reaches argv
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable

from embodiment.audio.endpoint import EndpointCloseReport, EndpointDegradation, FrameCallback

__all__ = [
    "DEGRADED_NO_BACKEND",
    "DEGRADED_DEVICE_UNRESOLVED",
    "DEGRADED_OPEN",
    "DEGRADED_WRITE_FAILED",
    "DEGRADED_CAPTURE_ENDED",
    "DEGRADED_PLAYBACK_OVERFLOW",
    "DEGRADED_DEVICE_MISMATCH",
    "DEGRADED_PIPEWIRE_UNAVAILABLE",
    "DEGRADED_PLAYBACK_QUIET",
    "CAPTURE_RATE_HZ",
    "CAPTURE_CHANNELS",
    "CAPTURE_CHANNEL_INDEX",
    "PLAYBACK_RATE_HZ",
    "PLAYBACK_CHANNELS",
    "PLAYBACK_VOLUME_FLOOR",
    "PLAYER_LATENCY_MS",
    "HostEndpoint",
]

from embodiment.audio.host.argv import (  # noqa: F401
    _build_capture_argv,
    _build_playback_argv,
    _default_which,
    _find_xvf3800_cards,
    _select_backend,
)
from embodiment.audio.host.capture import (  # noqa: F401
    _HostCapture,
)
from embodiment.audio.host.common import (  # noqa: F401
    _BARGE_IN_KILL_TIMEOUT_S,
    _CAPTURE_CHUNK_BYTES,
    _MAX_RETAINED_EVENTS,
    _OPEN_COOLDOWN_BASE_S,
    _OPEN_COOLDOWN_MAX_S,
    _PACE_LEAD_S,
    _PLAYBACK_BUFFER_SECONDS,
    _POLL_INTERVAL_S,
    _PW_DUMP_TIMEOUT_S,
    _PW_VERIFY_POLL_S,
    _PW_VERIFY_TOTAL_S,
    _SELF_EXIT_REAP_TIMEOUT_S,
    _TERMINATE_TIMEOUT_S,
    _WPCTL_TIMEOUT_S,
    _WPCTL_VOLUME_RE,
    _WRITE_SLICE_MS,
    CAPTURE_CHANNEL_INDEX,
    CAPTURE_CHANNELS,
    CAPTURE_RATE_HZ,
    DEGRADED_CAPTURE_ENDED,
    DEGRADED_DEVICE_MISMATCH,
    DEGRADED_DEVICE_UNRESOLVED,
    DEGRADED_NO_BACKEND,
    DEGRADED_OPEN,
    DEGRADED_PIPEWIRE_UNAVAILABLE,
    DEGRADED_PLAYBACK_OVERFLOW,
    DEGRADED_PLAYBACK_QUIET,
    DEGRADED_WRITE_FAILED,
    PLAYBACK_CHANNELS,
    PLAYBACK_RATE_HZ,
    PLAYBACK_VOLUME_FLOOR,
    PLAYER_LATENCY_MS,
)
from embodiment.audio.host.lifecycle import (  # noqa: F401
    _HostLifecycle,
)
from embodiment.audio.host.pipewire import (  # noqa: F401
    _HostPipewire,
)
from embodiment.audio.host.playback import (  # noqa: F401
    _HostPlayback,
)
from embodiment.audio.host.proc import (  # noqa: F401
    _SECRET_SUFFIXES,
    _child_env,
    _close_pipes,
    _describe_process_exit,
    _import_numpy,
    _select_channel,
)
from embodiment.audio.host.pw import (  # noqa: F401
    _PW_SINK_CLASS,
    _PW_SOURCE_CLASS,
    _PW_STREAM_INPUT_CLASS,
    _PW_STREAM_OUTPUT_CLASS,
    _pw_client_pids,
    _pw_find_device_node,
    _pw_find_stream_node,
    _pw_link_target_id,
    _pw_lone_name_match,
    _pw_nodes_by_class,
    _pw_stream_node_pid,
)
from embodiment.audio.host.status import (  # noqa: F401
    _HostStatus,
)
from embodiment.audio.host.writer import (  # noqa: F401
    _HostWriter,
)


class HostEndpoint(
    _HostStatus, _HostLifecycle, _HostCapture, _HostPlayback, _HostPipewire, _HostWriter
):
    """Subprocess-driven :class:`~embodiment.audio.endpoint.AudioEndpoint` (round 4, d4).

    Args:
        device: names the SAME physical device for BOTH directions (the
            array's hardware AEC needs its own output as the far-end
            reference — lobes-cli refuses a split mic/speaker pair for
            exactly this reason, and this module structurally cannot
            construct one, since there is only ever one setting). An ALSA
            card number (``"1"``) for the ``alsa`` backend, or a pipewire
            target name/id for ``pipewire``. ``None`` (the default)
            auto-detects the reSpeaker via ``/proc/asound/cards``,
            falling back to the ALSA/pipewire default device if none (or
            more than one) is found.
        backend: force ``"pipewire"`` or ``"alsa"``. ``None`` (the default)
            auto-selects via :func:`_select_backend`.
        which: injection seam for :func:`shutil.which` (tests fake PATH
            lookups without touching the real ``PATH``).
        popen: injection seam for :class:`subprocess.Popen` (tests substitute
            a real small Python child process — never a mock — per the
            round 4 brief).
        cards_path: injection seam for ``/proc/asound/cards``.
        queue_maxsize: unused placeholder kept for signature stability with
            earlier rounds; the playback bound is seconds-based (see
            :data:`_PLAYBACK_BUFFER_SECONDS`) and capture has no bounded
            queue any more — the reader thread does the whole pipeline
            inline (round 4: no PortAudio realtime-callback constraint to
            keep a queue between).
        numpy_importer: injection seam for the lazy numpy import.
    """

    def __init__(
        self,
        *,
        device: object = None,
        backend: str | None = None,
        which: Callable[[str], str | None] = _default_which,
        popen: Callable[..., "subprocess.Popen[bytes]"] = subprocess.Popen,
        cards_path: Path = Path("/proc/asound/cards"),
        queue_maxsize: int = 0,
        numpy_importer: Callable[[], Any] = _import_numpy,
    ) -> None:
        self._which = which
        self._popen = popen
        self._cards_path = cards_path
        self._np_importer = numpy_importer

        self._counter_lock = threading.RLock()
        # Opening a player: one thread at a time. D5 added a second caller of play() (the
        # arrival tone, on its own worker thread), and two threads that both saw no player
        # each spawned one. stop_playback() (barge-in) never takes this lock.
        self._playback_open_lock = threading.Lock()
        self._muted = False
        self._events: "deque[dict[str, object]]" = deque(maxlen=_MAX_RETAINED_EVENTS)
        self._mute_event_count = 0
        self._attached = False
        self._capturing = False
        self._closed = False
        self._on_frame: FrameCallback | None = None

        self._capture_proc: "subprocess.Popen[bytes] | None" = None
        self._capture_thread: threading.Thread | None = None
        self._capture_stop = threading.Event()

        self._playback_proc: "subprocess.Popen[bytes] | None" = None
        self._playback_chunks: "deque[bytes]" = deque()
        self._playback_queued_bytes = 0
        self._writer_pending = b""
        self._playback_written_samples = 0
        self._playback_total_pushed_samples = 0
        self._playback_stop_discarded_total = 0
        self._playback_overflow_count = 0
        self._playback_overflow_episode_active = False
        self._playback_generation = 0
        # Finding 4: write failures the writer attributed to a generation a
        # barge-in had already superseded — counted, never acted on.
        self._playback_stale_write_count = 0
        self._playing = False
        self._writer_thread: threading.Thread | None = None
        self._writer_stop = threading.Event()

        self._capture_muted_dropped = 0
        self._callback_errors = 0
        self._playback_dropped_no_device = 0
        self._output_degrade_attempts = 0
        self._out_open_cooldown_until = 0.0
        self._out_open_backoff_s = _OPEN_COOLDOWN_BASE_S

        self._last_close_report: EndpointCloseReport | None = None

        # Round 7b finding 2: a child SIGKILL could not confirm dead within
        # its wait bound becomes a zombie until reaped — tracked here and
        # retried (non-blocking) at every later stop/close.
        self._unreaped: "list[subprocess.Popen[bytes]]" = []

        self._degradation: EndpointDegradation | None = None
        self._degradation_in: EndpointDegradation | None = None
        self._degradation_out: EndpointDegradation | None = None

        # Round 7: resolved pipewire node identity (never an ALSA card
        # index) and the verify-don't-trust bookkeeping.
        self._pw_sink_node_id: object = None
        self._pw_sink_node_name: str | None = None
        self._pw_source_node_id: object = None
        self._pw_source_node_name: str | None = None
        self._playback_target_verified: bool | None = None
        self._capture_target_verified: bool | None = None
        self._playback_target_mismatch_count = 0
        self._capture_target_mismatch_count = 0
        # Round 9 finding 1: the stream-node pid match landed on more than
        # one un-pid-resolved pw-play/pw-record candidate — never a guess,
        # counted and treated as unverified.
        self._playback_target_ambiguous_count = 0
        self._capture_target_ambiguous_count = 0

        # Round 8: the resolved sink's own volume, read (never set) via
        # `wpctl`. None until a pipewire sink is resolved and successfully
        # queried; stays None forever on the alsa backend.
        self._playback_volume: float | None = None
        self._playback_muted_by_system: bool | None = None
        self._playback_volume_unparsable_count = 0
        self._playback_quiet_count = 0

        self._backend = backend or _select_backend(self._which)
        if self._backend is None:
            self._degradation = EndpointDegradation(
                DEGRADED_NO_BACKEND, "no pipewire or alsa audio backend found on PATH"
            )

        # Whether `device` was configured EXPLICITLY, not auto-detected —
        # decides the pipewire matching needle below. An auto-detected ALSA
        # card number (a bare digit or two) is a terrible pipewire node.name
        # substring: "1" matched "...pci-0000_00_01.0-hdmi..." by accident
        # in testing. Only an explicit override is trusted as a name/serial
        # needle; auto-detect always falls back to the fixed "XVF3800".
        self._device_explicit = device is not None

        self._device: object = device
        if self._degradation is None and device is None:
            matches = _find_xvf3800_cards(self._cards_path)
            if len(matches) == 1:
                self._device = matches[0]
            elif len(matches) > 1:
                self._device = None
                self._degradation = EndpointDegradation(
                    DEGRADED_DEVICE_UNRESOLVED,
                    f"device auto-detect matched {len(matches)} candidates, need exactly 1",
                )
            # zero matches: fall back to the ALSA/pipewire default (None), not a fault.

        if self._degradation is None and self._backend == "pipewire":
            self._resolve_pipewire_targets()

    def stop_playback(self) -> int:
        """Barge-in: close stdin, SIGKILL AT ONCE (round 5 — no SIGTERM grace period).

        No drain grace period, no polite terminate-then-wait — that is the
        whole point of a barge-in: stop the sound NOW. A player process is
        disposable; the next :meth:`play` simply respawns one. Measured
        target: returns in under 200 ms with :attr:`playing` already
        ``False``. The writer's pacing (:data:`_PACE_LEAD_S`) means only
        about 100 ms of already-written-but-not-yet-sounding audio can
        possibly still be heard after this returns — a documented,
        unmeasured overshoot, not an unbounded one.

        :meth:`close`, by contrast, gives the player a brief chance to exit
        naturally on EOF first (see :meth:`_stop_playback_internal`'s
        ``drain_timeout``), since a normal end of session is not an
        interruption.
        """
        discarded, _close_failures = self._stop_playback_internal(drain_timeout=0.0)
        return discarded
