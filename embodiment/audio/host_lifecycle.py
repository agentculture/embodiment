"""The host endpoint's attach, detach, close and process termination.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Threads, and what changed about blocking them free (wave 1 lesson 6)
--------------------------------------------------------------------
Two threads this module owns: the capture reader and the playback writer.
Both read/write BLOCKING file objects (a subprocess's stdout/stdin pipe) —
there is no bounded ``queue.get(timeout=...)`` equivalent for a pipe read.
So :meth:`HostEndpoint._stop_capture` TERMINATES the capture subprocess
FIRST, before joining its reader thread: killing the process is what
unblocks the thread's ``stdout.read()`` call, not the ``threading.Event`` the
thread also checks between reads. The writer is simpler: the playback
subprocess is already torn down by :meth:`~HostEndpoint._stop_playback_internal`
(called first, in :meth:`~HostEndpoint.close`) before the writer is joined,
so a blocked ``stdin.write()`` fails fast (a broken pipe) rather than
hanging.

"""

from __future__ import annotations

import subprocess
import time

from embodiment.audio.endpoint import EndpointCloseReport, EndpointDegradation
from embodiment.audio.host_common import (
    _BARGE_IN_KILL_TIMEOUT_S,
    _OPEN_COOLDOWN_MAX_S,
    _TERMINATE_TIMEOUT_S,
)
from embodiment.audio.host_proc import _close_pipes
from embodiment.safe_reason import describe_exception


class _HostLifecycle:
    """Shared helpers, process termination and the close path (mixin of :class:`HostEndpoint`)."""

    # -- shared helpers ------------------------------------------------

    def _record_event(self, event: dict[str, object]) -> None:
        with self._counter_lock:
            self._events.append(event)
            if event.get("type") == "mute":
                self._mute_event_count += 1

    def _enter_output_degradation_reason(self, code: str, reason: str) -> None:
        """One recorded episode + a cooldown (round 3 finding 1/2), from a PLAIN reason string.

        Used directly by round 7's device-mismatch path (there is no
        exception to describe — the fault is a fact this module observed,
        not a caught error) and via :meth:`_enter_output_degradation` for
        every exception-carrying caller — one code path (lesson 8).
        """
        is_new_episode = self._degradation_out is None
        self._degradation_out = EndpointDegradation(code, reason)
        if is_new_episode:
            self._record_event({"type": "degraded", "code": code, "direction": "out"})
        with self._counter_lock:
            self._output_degrade_attempts += 1
        self._out_open_cooldown_until = time.monotonic() + self._out_open_backoff_s
        self._out_open_backoff_s = min(_OPEN_COOLDOWN_MAX_S, self._out_open_backoff_s * 2.0)

    def _enter_output_degradation(self, code: str, exc: BaseException, action: str) -> None:
        """Round 3 finding 1/2, unchanged: one recorded episode + a cooldown."""
        self._enter_output_degradation_reason(code, f"{action}: {describe_exception(exc)}")

    def _count_pipe_refusals(self, refused: int) -> None:
        """A pipe end that would not close is a recorded fault, not a silent one."""
        if refused:
            with self._counter_lock:
                self._callback_errors += refused

    def _terminate_process(
        self, proc: "subprocess.Popen[bytes]", timeout: float = _TERMINATE_TIMEOUT_S
    ) -> int:
        """Terminate, wait, kill if needed. Returns 1 if it never confirmed dead.

        Round 7b finding 2: a child that STILL will not confirm dead after
        the kill wait is not abandoned outright — it would become a zombie
        until this process happens to reap it. It goes into
        :attr:`_unreaped` instead, retried (non-blocking) by
        :meth:`_reap_unreaped` at every later stop/close.
        """
        if proc.poll() is not None:
            self._count_pipe_refusals(_close_pipes(proc))
            return 0
        try:
            proc.terminate()
        except Exception:
            with self._counter_lock:
                self._callback_errors += 1
        try:
            proc.wait(timeout=max(0.0, timeout))
            self._count_pipe_refusals(_close_pipes(proc))
            return 0
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=max(0.0, timeout))
            except Exception:
                with self._counter_lock:
                    self._callback_errors += 1
            if proc.poll() is not None:
                self._count_pipe_refusals(_close_pipes(proc))
                return 0
            self._unreaped.append(proc)
            return 1

    def _kill_process_fast(
        self, proc: "subprocess.Popen[bytes]", timeout: float = _BARGE_IN_KILL_TIMEOUT_S
    ) -> int:
        """SIGKILL at once, no SIGTERM grace period (round 5's barge-in path).

        A player process is disposable: the next play() simply respawns one.
        Waiting out a SIGTERM grace period before escalating (as
        :meth:`_terminate_process` does for a graceful close) is exactly what
        made round 4's own barge-in miss its 200 ms bound. Returns 1 if the
        OS never confirmed the kill within *timeout* (SIGKILL itself cannot
        be ignored, so this bounds the WAIT for reaping, not a grace period
        the child gets to use) — that child also joins :attr:`_unreaped`
        (round 7b finding 2), same as :meth:`_terminate_process`.
        """
        if proc.poll() is not None:
            self._count_pipe_refusals(_close_pipes(proc))
            return 0
        try:
            proc.kill()
        except Exception:
            with self._counter_lock:
                self._callback_errors += 1
        try:
            proc.wait(timeout=max(0.0, timeout))
            self._count_pipe_refusals(_close_pipes(proc))
            return 0
        except subprocess.TimeoutExpired:
            self._unreaped.append(proc)
            return 1

    def _reap_unreaped(self) -> None:
        """Non-blocking: poll() every previously-unconfirmed-dead child and
        drop it once the OS confirms it exited. Never blocks, never raises.
        """
        still: "list[subprocess.Popen[bytes]]" = []
        for proc in self._unreaped:
            try:
                if proc.poll() is None:
                    still.append(proc)
                else:
                    self._count_pipe_refusals(_close_pipes(proc))
            except Exception:
                with self._counter_lock:
                    self._callback_errors += 1
        self._unreaped = still

    # -- lifecycle ---------------------------------------------------------

    def attach(self) -> None:
        if self._attached:
            return
        self._closed = False
        self._attached = True

    def detach(self) -> None:
        self.stop_playback()
        self._stop_capture(timeout=2.0)
        self._stop_writer(timeout=2.0)
        self._attached = False

    def close(self, deadline: float) -> EndpointCloseReport:
        deadline = max(0.0, float(deadline))
        start = time.monotonic()

        self._reap_unreaped()

        # A normal end of session (unlike stop_playback()'s barge-in) gets a
        # brief chance to exit on its own after EOF — up to a THIRD of the
        # deadline, and a player that ignores EOF gets terminate+kill inside
        # a second third (finding 6), so a third is always left for the
        # capture/writer joins below even if the player uses its whole share.
        samples_discarded, playback_close_failures = self._stop_playback_internal(
            drain_timeout=deadline / 3.0
        )

        remaining = max(0.0, deadline - (time.monotonic() - start))
        capture_stopped, capture_close_failures = self._stop_capture(timeout=remaining / 2.0)

        remaining = max(0.0, deadline - (time.monotonic() - start))
        writer_stopped = self._stop_writer(timeout=remaining)

        # Once more (round 7b finding 2): catch anything that finished
        # dying during the teardown just above, so the report's count is as
        # fresh as this close() call can make it.
        self._reap_unreaped()

        self._attached = False
        self._closed = True
        elapsed = time.monotonic() - start
        report = EndpointCloseReport(
            capture_thread_stopped=capture_stopped,
            writer_thread_stopped=writer_stopped,
            samples_discarded=samples_discarded,
            elapsed_s=elapsed,
            streams_close_failed=playback_close_failures + capture_close_failures,
            children_unreaped=len(self._unreaped),
        )
        self._last_close_report = report
        return report
