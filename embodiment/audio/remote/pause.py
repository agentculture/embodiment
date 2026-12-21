"""The browser ear's pause and resume, for the barge-in decider (``barge_decider``).

A pause silences the device at once and loses nothing: the sender stops taking chunks, the
peer is told to drop what it holds (the same ``response.interrupted`` a stop sends, so the
page needs no new event: its player flushes on it and plays the next delta that arrives),
and the audio the peer was told to drop is put back at the front of the queue. That audio
is known exactly, because the sender keeps the chunks it sent whose playout has not yet
ended on its clock (at most :data:`~embodiment.audio.remote.common._PLAYBACK_LEAD_S` plus
the peer's jitter lead, about 0.4 s) and the chunk it had taken but not sent. A resume lets
the sender go on from there, so the listener hears the chunk that was sounding again (at
most one 20 ms slice twice) and no sentence is skipped.

While paused, ``play()`` still queues (the voice keeps handing the reply over) and
``playing`` reads ``True`` while anything is held, so a stop during the pause still cuts it.
A stop ends the pause.
"""

from __future__ import annotations

from collections import deque

from embodiment.audio.endpoint import SAMPLE_WIDTH_BYTES

#: The sent chunks remembered for a pause: 64 slices of 20 ms is 1.28 s, more than the
#: 0.25 s lead plus the 0.15 s jitter lead the peer may hold.
_SENT_TAIL_CHUNKS = 64


class _RemotePause:
    """Pause and resume (mixin of :class:`RemoteEndpoint`)."""

    def _init_pause(self) -> None:
        self._paused = False
        self._active_chunk: bytes | None = None
        self._sent_tail: "deque[tuple[bytes, float]]" = deque(maxlen=_SENT_TAIL_CHUNKS)
        self._pauses = 0
        self._resumes = 0
        self._pause_requeued_bytes = 0

    @property
    def paused(self) -> bool:
        return self._paused

    def pause_playback(self) -> int:
        """Silence the peer now and keep everything unheard for :meth:`resume_playback`.

        Returns the samples put back in front of the queue (sent but not yet sounded, plus
        the chunk taken but not sent). Idempotent; never raises.
        """
        with self._lock:
            if self._paused or self._closed:
                return 0
            self._paused = True
            self._pauses += 1
            now = self._pace_clock()
            front = [chunk for chunk, end in self._sent_tail if end > now]
            if self._active_chunk is not None and self._playback_active_bytes:
                front.append(self._active_chunk)
            sounding = bool(front) or now < self._playout_end
            # The sender drops what it holds when it sees the new generation: it is requeued.
            self._playback_generation += 1
            self._playback_active_bytes = 0
            self._active_chunk = None
            self._playout_end = 0.0
            self._sent_tail.clear()
            for chunk in reversed(front):
                self._playback_chunks.appendleft(chunk)
                self._playback_queued_bytes += len(chunk)
            requeued = sum(len(chunk) for chunk in front)
            self._pause_requeued_bytes += requeued
        if sounding and self._connection is not None:
            if self._enqueue_control(self._interrupted_json()):
                with self._lock:
                    self._playback_clears_sent += 1
        return requeued // SAMPLE_WIDTH_BYTES

    def resume_playback(self) -> int:
        """Let the sender go on from where the pause put it. Returns the samples held."""
        with self._lock:
            if not self._paused:
                return 0
            self._paused = False
            self._resumes += 1
            held = self._playback_queued_bytes
        self._wake_sender()
        return held // SAMPLE_WIDTH_BYTES

    def _wake_sender(self) -> None:
        loop = self._loop
        wake = self._playback_wake
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

    def _remember_sent(self, chunk: bytes, end: float, now: float) -> None:
        """Under the lock: one chunk sent, sounding until *end*; forget what has sounded."""
        while self._sent_tail and self._sent_tail[0][1] <= now:
            self._sent_tail.popleft()
        self._sent_tail.append((chunk, end))

    def pause_status(self) -> dict[str, int | bool]:
        with self._lock:
            return {
                "paused": self._paused,
                "pauses": self._pauses,
                "resumes": self._resumes,
                "pause_requeued_samples": self._pause_requeued_bytes // SAMPLE_WIDTH_BYTES,
            }
