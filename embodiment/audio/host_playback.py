"""The host endpoint's playback path.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Playback still buffers the WHOLE reply (round 2 finding 1, unchanged)
--------------------------------------------------------------------------
Every chunk :meth:`~HostEndpoint.play` receives is part of one sentence,
still queued in a byte-bounded FIFO (:data:`_PLAYBACK_BUFFER_SECONDS`, 120 s)
rather than a drop-oldest queue — a TTS stream delivering faster than
realtime must never silently lose the middle of a reply. Hitting the bound
refuses the NEW chunk and records one ``degraded`` event per overflow
episode under :data:`DEGRADED_PLAYBACK_OVERFLOW` (round 3 finding 3).

Barge-in is simpler with a process boundary, not just different
---------------------------------------------------------------------
Round 2/3 spent real effort making ``stop_playback()`` cut sounding audio
without a cheap way to interrupt a blocking device write — slicing every
``stream.write()`` to 20 ms, a "generation" stamp checked between slices, an
``abort()``-if-available-else-reopen dance. A subprocess makes the CUT
structurally simpler: closing stdin and SIGKILLing the player stops the
sound at the OS level almost immediately, no per-write slicing needed for
the cut itself. The trade-off: there is no cheap "keep the pipe open across
a barge-in" the way round 3's follow-up fix kept a sounddevice stream open
by calling ``abort()`` — every barge-in costs a fresh process spawn on the
next ``play()``.

"""

from __future__ import annotations

import subprocess
import time

from embodiment.audio.endpoint import SAMPLE_WIDTH_BYTES
from embodiment.audio.host_argv import _build_playback_argv
from embodiment.audio.host_common import (
    _OPEN_COOLDOWN_BASE_S,
    _PLAYBACK_BUFFER_SECONDS,
    DEGRADED_DEVICE_MISMATCH,
    DEGRADED_OPEN,
    DEGRADED_PLAYBACK_OVERFLOW,
    DEGRADED_WRITE_FAILED,
    PLAYBACK_CHANNELS,
    PLAYBACK_RATE_HZ,
)
from embodiment.audio.host_proc import _child_env


class _HostPlayback:
    """Playback enqueue, the player process and write failures (mixin of :class:`HostEndpoint`)."""

    # -- playback --------------------------------------------------------

    def _playback_buffer_limit_samples(self) -> int:
        return int(_PLAYBACK_BUFFER_SECONDS * PLAYBACK_RATE_HZ)

    def play(self, frames: bytes) -> None:
        if not isinstance(frames, (bytes, bytearray)):
            return
        if self._degradation is not None or self._closed:
            return
        with self._playback_open_lock:
            if self._playback_proc is None and not self._open_playback_process():
                return

        chunk_bytes = bytes(frames)
        if not chunk_bytes:
            return
        self._enqueue_playback_chunk(chunk_bytes)

    def _open_playback_process(self) -> bool:
        """Spawn, start the writer for, and verify a fresh player.

        ``False`` means this ``play()`` call drops its chunk: the cooldown
        after a dead player, a spawn failure, or a stream that linked to the
        wrong device (killed at once). Side effects in the original order.
        """
        if self._degradation_out is not None and time.monotonic() < self._out_open_cooldown_until:
            # Round 3 finding 1, recurring at a process spawn: a dead
            # player does NOT get retried on every play() call.
            with self._counter_lock:
                self._playback_dropped_no_device += 1
            return False

        was_degraded = self._degradation_out is not None
        proc = self._spawn_playback_process()
        if proc is None:
            return False
        if was_degraded:
            self._degradation_out = None
            self._out_open_backoff_s = _OPEN_COOLDOWN_BASE_S
            self._record_event({"type": "recovered", "direction": "out"})
        self._playback_proc = proc
        self._start_writer()
        self._attached = True

        # Round 7 (BLOCKER): verify, don't trust. An unresolvable
        # `--target` silently falls back to pipewire's default sink —
        # exactly how a reply ended up on the HDMI monitor instead of
        # the reSpeaker. Confirm the stream actually linked to the
        # resolved node; if not, kill it AT ONCE (never let audio keep
        # flowing to the wrong device) rather than merely flag it.
        verified = self._verify_pipewire_link(proc, playback=True)
        if verified is None:
            return True
        self._playback_target_verified = verified
        if not verified:
            self._handle_playback_mismatch()
            return False
        return True

    def _spawn_playback_process(self) -> "subprocess.Popen[bytes] | None":
        """The player subprocess, or ``None`` after a spawn failure — recorded
        as DEGRADED_OPEN (cooldown armed) and one dropped chunk."""
        playback_target = self._pw_sink_node_name if self._backend == "pipewire" else self._device
        argv = _build_playback_argv(
            self._backend, playback_target, PLAYBACK_RATE_HZ, PLAYBACK_CHANNELS
        )
        try:
            return self._popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=_child_env(),
            )
        except OSError as exc:
            self._enter_output_degradation(
                DEGRADED_OPEN, exc, "playback subprocess failed to start"
            )
            with self._counter_lock:
                self._playback_dropped_no_device += 1
            return None

    def _enqueue_playback_chunk(self, chunk_bytes: bytes) -> None:
        """Queue one chunk for the writer under the buffer bound, all under
        ``_counter_lock``: a vanished player drops it, an overflow is named
        once per episode and counted, otherwise it is pushed."""
        limit_samples = self._playback_buffer_limit_samples()
        with self._counter_lock:
            if self._playback_proc is None:
                # A concurrent stop_playback()/write failure tore down the
                # process while this call was above this lock — never
                # silently queue a chunk for a player that no longer exists
                # (round 3's play()/stop_playback() interleaving fix,
                # recurring at a process reference instead of a stream one).
                self._playback_dropped_no_device += 1
                return
            in_flight = (
                self._playback_queued_bytes + len(self._writer_pending)
            ) // SAMPLE_WIDTH_BYTES
            if in_flight + len(chunk_bytes) // SAMPLE_WIDTH_BYTES > limit_samples:
                self._note_playback_overflow()
                return
            self._playback_overflow_episode_active = False
            self._playback_chunks.append(chunk_bytes)
            self._playback_queued_bytes += len(chunk_bytes)
            self._playback_total_pushed_samples += len(chunk_bytes) // SAMPLE_WIDTH_BYTES
            self._playing = True

    def _note_playback_overflow(self) -> None:
        """Caller holds ``_counter_lock``. One degraded event per episode, every drop counted."""
        if not self._playback_overflow_episode_active:
            self._playback_overflow_episode_active = True
            self._record_event(
                {"type": "degraded", "code": DEGRADED_PLAYBACK_OVERFLOW, "direction": "out"}
            )
        self._playback_overflow_count += 1

    def _stop_playback_internal(self, *, drain_timeout: float = 0.0) -> tuple[int, int]:
        self._reap_unreaped()
        with self._counter_lock:
            discarded = (
                self._playback_queued_bytes + len(self._writer_pending)
            ) // SAMPLE_WIDTH_BYTES
            self._playback_chunks.clear()
            self._playback_queued_bytes = 0
            self._writer_pending = b""
            self._playback_stop_discarded_total += discarded
            self._playback_generation += 1
            self._playing = False
            proc = self._playback_proc
            self._playback_proc = None

        close_failures = 0
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                with self._counter_lock:
                    self._callback_errors += 1
            if drain_timeout > 0.0:
                try:
                    proc.wait(timeout=drain_timeout)
                except subprocess.TimeoutExpired:
                    # Review finding 6 (PR #87): the default 3 s + 3 s here
                    # let close(1.0) run for seconds. The escalation gets
                    # the same share the drain had, split between the
                    # SIGTERM wait and the SIGKILL wait, so this whole
                    # branch stays within 2x the drain share — lesson 1:
                    # a clock sized against the wrong quantity.
                    close_failures = self._terminate_process(proc, timeout=drain_timeout / 2.0)
            else:
                # Barge-in: SIGKILL at once, no SIGTERM grace period (round 5).
                close_failures = self._kill_process_fast(proc)
        return discarded, close_failures

    @property
    def playing(self) -> bool:
        return self._playing

    def _handle_write_failure(self, exc: BaseException, generation: int) -> None:
        """Round 3 finding 2, recurring at a pipe: never silent, never hammered again.

        *generation* is the :attr:`_playback_generation` the writer read
        together with the proc it wrote to. Review finding 4 (PR #87): the
        writer reads ``proc`` under the lock, releases it, and writes; a
        ``stop_playback()`` in that window closes THAT stdin, so the flush
        raises — but by the time this runs ``_playback_proc`` is ``None``
        or the player the next ``play()`` just spawned. Tearing that one
        down and arming the write-failed cooldown dropped the reply after a
        barge-in. A failure from a superseded generation is counted as a
        stale write and touches nothing else.
        """
        with self._counter_lock:
            if generation != self._playback_generation:
                self._playback_stale_write_count += 1
                return
            proc = self._playback_proc
            self._playback_proc = None
            discarded = (
                self._playback_queued_bytes + len(self._writer_pending)
            ) // SAMPLE_WIDTH_BYTES
            self._playback_chunks.clear()
            self._playback_queued_bytes = 0
            self._writer_pending = b""
            self._playback_stop_discarded_total += discarded
            self._playback_generation += 1
            self._playing = False
        if proc is not None:
            self._terminate_process(proc)
        self._enter_output_degradation(DEGRADED_WRITE_FAILED, exc, "playback write failed")

    def _handle_playback_mismatch(self) -> None:
        """Round 7 (BLOCKER): the just-started playback stream linked to the
        WRONG pipewire node. Kill it immediately — SIGKILL, same as a
        barge-in, never a graceful drain — so no more audio flows to the
        wrong device, discard whatever was already queued for it, and enter
        the same cooldown-gated degradation as any other output fault.
        """
        with self._counter_lock:
            proc = self._playback_proc
            self._playback_proc = None
            discarded = (
                self._playback_queued_bytes + len(self._writer_pending)
            ) // SAMPLE_WIDTH_BYTES
            self._playback_chunks.clear()
            self._playback_queued_bytes = 0
            self._writer_pending = b""
            self._playback_stop_discarded_total += discarded
            self._playback_generation += 1
            self._playing = False
            self._playback_target_mismatch_count += 1
        if proc is not None:
            self._kill_process_fast(proc)
        self._enter_output_degradation_reason(
            DEGRADED_DEVICE_MISMATCH, "playback stream linked to an unexpected device"
        )
