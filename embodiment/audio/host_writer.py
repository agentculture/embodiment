"""The host endpoint's paced writer thread.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Round 5: pacing is a SEPARATE problem the cut alone did not solve
---------------------------------------------------------------------
A live device probe of round 4 found that ``play()`` handed a whole reply to
the writer, which wrote it into the player's stdin as fast as the pipe would
take it — a 3 s reply landed in ``pw-play``'s stdin within 0.3 s. Three
consequences: (a) ``playback_written_samples``/``playing`` stopped
describing what was actually SOUNDING — ``playing`` went ``False`` while
~2.7 s of audio was still buffered in the pipe/player; (b) a barge-in had
nothing left in THIS module's own FIFO to discard, so ``stop_playback()``
had to fall back to killing a process that already held seconds of unplayed
audio; (c) that fallback used :meth:`~HostEndpoint._terminate_process`'s
graceful SIGTERM-then-wait path, which could take up to
:data:`_TERMINATE_TIMEOUT_S` (3 s) — measured at 1.3 s on one run, far past
the ~200 ms barge-in bound the voice works to.

Both halves are fixed. :meth:`HostEndpoint._writer_loop` now PACES itself
against a monotonic clock, writing :data:`_WRITE_SLICE_MS` (20 ms) slices
and staying at most :data:`_PACE_LEAD_S` (100 ms) ahead of real playback
time — slicing across `play()` call boundaries, since a caller's own
chunking has nothing to do with a pacing granularity. This means the FIFO
(:attr:`HostEndpoint._playback_chunks` plus the writer's own
:attr:`~HostEndpoint._writer_pending` tail) genuinely holds "the rest of the
reply" at any moment, so ``written`` approximates played, ``playing`` is
true while audio is actually sounding, and :meth:`~HostEndpoint.stop_playback`
has a real, non-zero count to discard. And ``stop_playback()`` itself no
longer goes through the graceful path at all: it closes stdin and SIGKILLs
the player AT ONCE (:meth:`~HostEndpoint._kill_process_fast`, bounded by
:data:`_BARGE_IN_KILL_TIMEOUT_S`) — a player process is disposable, and the
next ``play()`` simply respawns one. :data:`_PACE_LEAD_S`'s ~100 ms is the
DOCUMENTED, unmeasured overshoot this buys: audio already written into the
pipe/player by the moment of a barge-in can still be heard for about that
long, which is the accepted cost of never letting the player underrun
between writer wake-ups. :meth:`~HostEndpoint.close`, unlike
``stop_playback()``, keeps its graceful natural-EOF drain window — a normal
end of session is not an interruption.

"""

from __future__ import annotations

import subprocess
import threading
import time

from embodiment.audio.endpoint import SAMPLE_WIDTH_BYTES
from embodiment.audio.host_common import (
    _PACE_LEAD_S,
    _POLL_INTERVAL_S,
    _WRITE_SLICE_MS,
    PLAYBACK_RATE_HZ,
)


class _HostWriter:
    """The writer thread, slice pacing and commit (mixin of :class:`HostEndpoint`)."""

    def _start_writer(self) -> None:
        if self._writer_thread is not None:
            return
        self._writer_stop.clear()
        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="embodiment-audio-host-writer", daemon=True
        )
        self._writer_thread.start()

    def _stop_writer(self, timeout: float = 2.0) -> bool:
        self._writer_stop.set()
        thread = self._writer_thread
        self._writer_thread = None
        stopped = True
        if thread is not None:
            thread.join(timeout=max(0.0, timeout))
            stopped = not thread.is_alive()
        return stopped

    def _writer_loop(self) -> None:
        """Write PACED 20 ms slices, staying at most :data:`_PACE_LEAD_S` ahead
        of real playback time (round 5) — never a whole `play()` chunk dumped
        into the pipe at once. This is what makes ``written``/``playing``
        describe what is actually sounding, and what leaves
        :meth:`stop_playback` something real to discard from the FIFO
        instead of a player already holding seconds of unplayed audio.

        Slicing happens ACROSS chunk boundaries (chunks queued by separate
        `play()` calls are concatenated into :attr:`_writer_pending`, a flat
        byte buffer), because a caller's own chunking has nothing to do with
        a 20 ms pacing granularity.

        The clock measures AUDIO, never wall time (2026-09-22, diagnosed
        from the live daemon's ledger — lesson 1, a clock sized against the
        wrong quantity): it is anchored when the stream starts or RESUMES
        after an idle gap, not once at spawn. Anchored at spawn only, an idle
        gap of G seconds read as being G seconds behind real time, and the
        next reply was written into the pipe at once — a whole short
        sentence fits the 64 KiB kernel pipe without one blocking write —
        so ``playing`` flipped False within milliseconds of ``play()`` while
        the player still held over a second of unsounded audio. The voice's
        pacing loop then recorded the whole sentence as
        ``voice-pace-stalled`` ("endpoint never reported playing"), and the
        daemon's barge-in, which reads the same ``playing``, had nothing to
        stop. Idle time is not debt the pipe is owed.
        """
        slice_bytes = int(PLAYBACK_RATE_HZ * _WRITE_SLICE_MS / 1000) * SAMPLE_WIDTH_BYTES
        clock_start = 0.0
        samples_written_for_clock = 0
        active_proc: "subprocess.Popen[bytes] | None" = None
        idle = True

        while not self._writer_stop.is_set():
            with self._counter_lock:
                proc = self._playback_proc
                # Read WITH the proc, under the same lock: a write failure
                # is attributed to the generation it belongs to (finding 4).
                generation = self._playback_generation
                if proc is not active_proc:
                    # A fresh process (first play(), or a respawn after a
                    # barge-in/write-failure): pacing restarts from now,
                    # never carries a stale clock across processes.
                    active_proc = proc
                    idle = True
                slice_ = self._next_write_slice(proc, slice_bytes)

            if slice_ is None:
                idle = True
                time.sleep(_POLL_INTERVAL_S)
                continue
            if idle:
                # Audio resumes after a gap (or starts): the clock restarts
                # from THIS slice, so the writer stays at most _PACE_LEAD_S
                # ahead of what is sounding, not G seconds of gap ahead.
                clock_start = time.monotonic()
                samples_written_for_clock = 0
                idle = False

            target_time = clock_start + samples_written_for_clock / PLAYBACK_RATE_HZ
            lead = target_time - time.monotonic()
            if lead > _PACE_LEAD_S:
                time.sleep(min(_POLL_INTERVAL_S, lead - _PACE_LEAD_S))
                continue

            try:
                proc.stdin.write(slice_)  # type: ignore[union-attr]
                proc.stdin.flush()  # type: ignore[union-attr]
            except Exception as exc:
                self._handle_write_failure(exc, generation)
                active_proc = None  # force a fresh clock for whatever comes next
                continue

            self._commit_written_slice(slice_)
            samples_written_for_clock += len(slice_) // SAMPLE_WIDTH_BYTES

    def _next_write_slice(
        self, proc: "subprocess.Popen[bytes] | None", slice_bytes: int
    ) -> "bytes | None":
        """Caller holds ``_counter_lock``. Top up :attr:`_writer_pending` from
        the queued chunks to at least one slice and return the front slice
        (possibly shorter, at the tail), or ``None`` when there is no live
        pipe or nothing pending."""
        if proc is None or proc.stdin is None:
            return None
        while len(self._writer_pending) < slice_bytes:
            try:
                extra = self._playback_chunks.popleft()
            except IndexError:
                break
            self._playback_queued_bytes -= len(extra)
            self._writer_pending += extra
        if self._writer_pending:
            return self._writer_pending[:slice_bytes]
        return None

    def _commit_written_slice(self, slice_: bytes) -> None:
        """Advance the counters for one slice the pipe accepted."""
        with self._counter_lock:
            # Only advance state if this write's bytes are still the
            # front of `_writer_pending` — a concurrent stop_playback()/
            # write-failure may have cleared it while this thread was
            # blocked inside write() above.
            if self._writer_pending[: len(slice_)] == slice_:
                self._writer_pending = self._writer_pending[len(slice_) :]
            self._playback_written_samples += len(slice_) // SAMPLE_WIDTH_BYTES
            self._playing = bool(self._playback_chunks) or bool(self._writer_pending)
