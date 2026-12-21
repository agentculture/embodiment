"""The browser ear's playback: control queue, sender loop and chunks.

Moved out of :mod:`embodiment.audio.remote` (which re-exports every name here) to keep that
module under the line cap.

"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from embodiment.audio.endpoint import SAMPLE_RATE_HZ, SAMPLE_WIDTH_BYTES
from embodiment.audio.remote.common import (
    _MAX_INFLIGHT_CONTROL_SENDS,
    _NO_PEER_RETRY_S,
    _PEER_JITTER_S,
    _PLAYBACK_BUFFER_SECONDS,
    _PLAYBACK_LEAD_S,
    _SENDER_POLL_S,
    _SLICE_BYTES,
    _slices,
)


class _RemotePlayback:
    """Control sends, playback and the sender loop (mixin of :class:`RemoteEndpoint`)."""

    def _enqueue_control(self, frame_json: str) -> None:
        """Fire-and-forget: send one small control-plane reply, best effort.

        Bounded (round 4 finding 3): at most :data:`_MAX_INFLIGHT_CONTROL_SENDS`
        of these may be outstanding at once. A burst past the cap (a peer
        that stops reading while still sending ``session.update``) drops the
        NEW send and counts it, rather than piling up one fire-and-forget
        task per message without limit.
        """
        loop = self._loop
        connection = self._connection
        if loop is None or connection is None:
            return
        with self._lock:
            if self._control_sends_inflight >= _MAX_INFLIGHT_CONTROL_SENDS:
                self._control_sends_dropped += 1
                return
            self._control_sends_inflight += 1
        try:
            loop.call_soon_threadsafe(self._schedule_send, connection, frame_json)
        except RuntimeError:
            with self._lock:
                self._control_sends_inflight -= 1

    def _schedule_send(self, connection: Any, frame_json: str) -> None:

        async def _send() -> None:
            try:
                await connection.send(frame_json)
            except Exception:  # noqa: BLE001  # a control reply the peer never gets
                with self._lock:
                    self._send_errors += 1
            finally:
                with self._lock:
                    self._control_sends_inflight -= 1

        asyncio.get_running_loop().create_task(_send())

    # -- playback ----------------------------------------------------------

    def play(self, frames: bytes) -> None:
        if not isinstance(frames, (bytes, bytearray)):
            return
        frames = bytes(frames)
        if not frames or self._closed:
            return

        limit = int(_PLAYBACK_BUFFER_SECONDS * SAMPLE_RATE_HZ) * SAMPLE_WIDTH_BYTES
        with self._lock:
            in_flight = self._playback_queued_bytes + self._playback_active_bytes
            if in_flight + len(frames) > limit:
                self._playback_overflow_count += 1
                return
            for piece in _slices(frames, _SLICE_BYTES):
                self._playback_chunks.append(piece)
                self._playback_queued_bytes += len(piece)
            self._playing = True

        loop = self._loop
        wake = self._playback_wake
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

    def stop_playback(self) -> int:
        """Drop what is queued and tell the peer to drop what it has scheduled.

        The ``response.interrupted`` event goes out once per stop, and only when something
        was still queued here or still sounding on the peer's estimated clock: a stop with
        nothing playing sends nothing.
        """
        with self._lock:
            discarded_bytes = self._playback_queued_bytes + self._playback_active_bytes
            sounding = discarded_bytes > 0 or self._pace_clock() < self._playout_end
            self._playout_end = 0.0
            self._playback_generation += 1
            discarded_samples = discarded_bytes // SAMPLE_WIDTH_BYTES
            self._playback_chunks.clear()
            self._playback_queued_bytes = 0
            self._playback_active_bytes = 0
            # SAMPLES, not bytes — matches embodiment.audio.host.HostEndpoint's
            # own ``_playback_stop_discarded_total`` convention, so a host
            # reading ``status()`` from either endpoint reads the same unit.
            self._playback_stop_discarded_total += discarded_samples
            self._playing = False
        if sounding and self._connection is not None:
            with self._lock:
                self._playback_clears_sent += 1
            self._enqueue_control(self._interrupted_json())
        return discarded_samples

    @property
    def playing(self) -> bool:
        """True while audio is queued here or the peer is still sounding what was sent."""
        with self._lock:
            if not self._playing:
                return False
            if self._playback_chunks or self._playback_active_bytes:
                return True
            if self._pace_clock() < self._playout_end:
                return True
            self._playing = False
            return False

    async def _sender_loop(self) -> None:

        while True:
            chunk = self._take_playback_chunk()
            if chunk is None:
                await self._wait_for_playback()
                continue

            connection = self._connection
            if connection is None:
                await self._requeue_for_peer(chunk)
                continue

            if await self._pace(chunk):
                await self._send_playback_chunk(connection, chunk)

    async def _pace(self, chunk: bytes) -> bool:
        """Wait until sending *chunk* keeps at most :data:`_PLAYBACK_LEAD_S` ahead of the
        peer's playout; ``False`` when a stop came meanwhile (the chunk is then dropped)."""
        with self._lock:
            generation = self._playback_generation
            ahead = self._playout_end - self._pace_clock() - _PLAYBACK_LEAD_S
        if ahead > 0:
            await asyncio.sleep(ahead)
        with self._lock:
            if generation == self._playback_generation:
                return True
            if self._playback_active_bytes == len(chunk):
                self._playback_active_bytes = 0
        return False

    def _take_playback_chunk(self) -> Optional[bytes]:
        """Pop the next queued chunk and mark it active; ``None`` when idle."""
        with self._lock:
            if not self._playback_chunks:
                return None
            chunk = self._playback_chunks.popleft()
            self._playback_queued_bytes -= len(chunk)
            self._playback_active_bytes = len(chunk)
        return chunk

    async def _wait_for_playback(self) -> None:
        """Sleep until ``play()`` wakes the loop, or one poll interval passes."""
        try:
            await asyncio.wait_for(self._playback_wake.wait(), timeout=_SENDER_POLL_S)
        except asyncio.TimeoutError:
            pass
        self._playback_wake.clear()

    async def _requeue_for_peer(self, chunk: bytes) -> None:
        # Nothing to send to yet — keep the chunk queued (front) and
        # wait for a peer; playback is never silently dropped just
        # because nobody has connected.
        with self._lock:
            self._playback_chunks.appendleft(chunk)
            self._playback_queued_bytes += len(chunk)
            self._playback_active_bytes = 0
        await asyncio.sleep(_NO_PEER_RETRY_S)

    async def _send_playback_chunk(self, connection: Any, chunk: bytes) -> None:
        """Send one active chunk; a failed send is counted and the chunk dropped."""
        try:
            await connection.send(self._audio_delta_json(chunk))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  # the peer vanished mid-send
            with self._lock:
                self._send_errors += 1
                self._playback_active_bytes = 0
            return

        with self._lock:
            self._playback_sent_bytes += len(chunk)
            self._playback_active_bytes = 0
            # The peer sounds it after what it already holds: the playout clock moves on.
            now = self._pace_clock()
            seconds = len(chunk) / (SAMPLE_RATE_HZ * SAMPLE_WIDTH_BYTES)
            start = self._playout_end if self._playout_end > now else now + _PEER_JITTER_S
            self._playout_end = start + seconds
