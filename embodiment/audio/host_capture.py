"""The host endpoint's capture path.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Mute is enforced in the capture path (plan obligation ``o8``), unchanged
-----------------------------------------------------------------------
The drop happens in :meth:`HostEndpoint._capture_loop`, BEFORE channel
selection — the only code path that ever calls the ``on_frame`` callback a
caller registered through
:meth:`~HostEndpoint.start_capture`. Bounded event log
(:data:`_MAX_RETAINED_EVENTS`) + an exact, never-capped mute-transition
counter: round 2 finding 6a's fix, unchanged by the rewrite.

"""

from __future__ import annotations

import subprocess
import threading
from typing import IO

from embodiment.audio.endpoint import EndpointDegradation, FrameCallback
from embodiment.audio.host_argv import _build_capture_argv
from embodiment.audio.host_common import (
    _CAPTURE_CHUNK_BYTES,
    _SELF_EXIT_REAP_TIMEOUT_S,
    CAPTURE_CHANNEL_INDEX,
    CAPTURE_CHANNELS,
    CAPTURE_RATE_HZ,
    DEGRADED_CAPTURE_ENDED,
    DEGRADED_DEVICE_MISMATCH,
    DEGRADED_OPEN,
)
from embodiment.audio.host_proc import _child_env, _describe_process_exit, _select_channel
from embodiment.safe_reason import describe_exception


class _HostCapture:
    """Capture start/stop, the reader loop and delivery (mixin of :class:`HostEndpoint`)."""

    # -- capture -------------------------------------------------------

    def start_capture(self, on_frame: FrameCallback) -> None:
        self._on_frame = on_frame
        if self._degradation is not None or self._closed:
            return
        if self._capturing:
            return

        capture_target = self._pw_source_node_name if self._backend == "pipewire" else self._device
        argv = _build_capture_argv(self._backend, capture_target, CAPTURE_RATE_HZ, CAPTURE_CHANNELS)
        was_degraded = self._degradation_in is not None
        try:
            proc = self._popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_child_env(),
            )
        except OSError as exc:
            self._degradation_in = EndpointDegradation(
                DEGRADED_OPEN, f"capture subprocess failed to start: {describe_exception(exc)}"
            )
            return

        if was_degraded:
            self._degradation_in = None
            self._record_event({"type": "recovered", "direction": "in"})

        thread = threading.Thread(
            target=self._capture_loop,
            args=(proc,),
            name="embodiment-audio-host-capture",
            daemon=True,
        )
        with self._counter_lock:
            # Finding 5: the capture thread clears these itself on a
            # self-exit, so every writer of them holds the lock.
            self._capture_proc = proc
            self._capture_stop.clear()
            self._capture_thread = thread
            self._capturing = True
        thread.start()
        self._attached = True

        # Round 7: verify, don't trust — confirm the stream actually linked
        # to the resolved source node rather than assuming --target worked.
        verified = self._verify_pipewire_link(proc, playback=False)
        if verified is not None:
            self._capture_target_verified = verified
            if not verified:
                with self._counter_lock:
                    self._capture_target_mismatch_count += 1
                self._degradation_in = EndpointDegradation(
                    DEGRADED_DEVICE_MISMATCH, "capture stream linked to an unexpected device"
                )

    def stop_capture(self) -> None:
        self._stop_capture(timeout=2.0)

    def _stop_capture(self, timeout: float) -> tuple[bool, int]:
        """Terminate the subprocess FIRST — that is what unblocks the reader's
        pipe read (see the module docstring's threads section)."""
        self._reap_unreaped()
        with self._counter_lock:
            self._capture_stop.set()
            proc = self._capture_proc
            self._capture_proc = None
            thread = self._capture_thread
            self._capture_thread = None
            self._capturing = False
        half = max(0.0, timeout) / 2.0
        close_failures = 0
        if proc is not None:
            close_failures = self._terminate_process(proc, timeout=half)

        stopped = True
        if thread is not None:
            thread.join(timeout=half)
            stopped = not thread.is_alive()
        return stopped, close_failures

    def _capture_loop(self, proc: "subprocess.Popen[bytes]") -> None:
        """This module's own thread: read, mute-check, select channel, deliver.

        Mute drops bytes here, BEFORE channel selection and BEFORE delivery
        — before encode, matching plan obligation o8. Frames are delivered
        at :data:`CAPTURE_RATE_HZ` (16 kHz), the device's own native rate —
        decision 15 (operator, issue #85): NO resample to
        :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ` happens here any
        more (see the module docstring). Never raises out.
        """
        stdout = proc.stdout
        ended_cleanly = False
        while not self._capture_stop.is_set():
            raw = self._read_capture_chunk(stdout)
            if raw is None:
                break
            if not raw:
                ended_cleanly = True
                break

            if self._muted:
                with self._counter_lock:
                    self._capture_muted_dropped += 1
                continue

            self._deliver_capture_chunk(raw)

        if self._capture_stop.is_set():
            return  # a requested stop: _stop_capture owns the reap and the state
        if ended_cleanly:
            # The subprocess exited (EOF) without stop_capture() asking it to
            # — a real fault (device unplugged, subprocess crashed), not a
            # teardown. Recorded and named — see status()'s degradation_in.
            self._degradation_in = EndpointDegradation(
                DEGRADED_CAPTURE_ENDED, f"capture subprocess ended: {_describe_process_exit(proc)}"
            )
        self._release_self_ended_capture(proc)

    def _release_self_ended_capture(self, proc: "subprocess.Popen[bytes]") -> None:
        """The capture loop ended on its own (EOF or a read fault), not by a
        requested stop. Review finding 5 (PR #87): leaving ``_capturing``,
        ``_capture_proc`` and ``_capture_thread`` set made ``status()`` lie,
        the next ``start_capture()`` a no-op and the child a zombie holding
        two open pipe ends. Reap it (bounded), close its pipes, and clear the
        shared state — only if that state is still THIS loop's, so a
        concurrent ``_stop_capture``/restart is never undone. The
        degradation recorded above is left in place.
        """
        # An EOF means the child has already closed stdout, so this wait is
        # normally instant; a child that lingers past the bound joins
        # `_unreaped` (round 7b finding 2) rather than blocking this thread.
        self._terminate_process(proc, timeout=_SELF_EXIT_REAP_TIMEOUT_S)
        with self._counter_lock:
            if self._capture_proc is proc:
                self._capture_proc = None
                self._capturing = False
            if self._capture_thread is threading.current_thread():
                self._capture_thread = None

    def _count_callback_error(self) -> None:
        with self._counter_lock:
            self._callback_errors += 1

    def _read_capture_chunk(self, stdout: "IO[bytes] | None") -> "bytes | None":
        """One blocking pipe read for :meth:`_capture_loop`.

        ``b""`` is EOF (the subprocess ended); ``None`` is a read fault,
        counted on ``callback_errors`` — the loop ends on either.
        """
        try:
            return stdout.read(_CAPTURE_CHUNK_BYTES) if stdout is not None else b""
        except Exception:
            self._count_callback_error()
            return None

    def _deliver_capture_chunk(self, raw: bytes) -> None:
        """Select the configured channel and hand the frame to ``on_frame``.

        A failing numpy import / channel select and a raising callback are
        each ONE ``callback_errors`` tick for this chunk; neither ends
        capture and nothing raises out.
        """
        try:
            np = self._np_importer()
            selected = _select_channel(np, raw, CAPTURE_CHANNELS, CAPTURE_CHANNEL_INDEX)
        except Exception:
            self._count_callback_error()
            return

        callback = self._on_frame
        if callback is None:
            return
        try:
            callback(selected)
        except Exception:
            self._count_callback_error()
