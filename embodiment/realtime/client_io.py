"""The realtime ears' audio out, events in and shutdown.

Moved out of :mod:`embodiment.realtime.client` (which re-exports every name
here) to keep that module under the line cap; the sections below are the
parts of its design record that describe this code.


Backpressure
------------
:meth:`send_audio` never blocks and never grows without bound. It is designed
to be called from a capture callback, so it takes a lock, appends to a
byte-bounded queue and returns. When the socket stalls, the **oldest** frames
are dropped — in a live conversation the newest audio is the audio that still
matters — and every drop is counted and surfaced in :meth:`status`. The bound
defaults to five seconds of wire audio, derived from the rate rather than
picked: ``24000 Hz x 2 bytes x 5 s``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, AsyncIterator, Optional

from embodiment.realtime import wire
from embodiment.realtime.client_codes import (
    AUDIO_DROPPED,
    AUDIO_NOT_BYTES,
    CLOSE_INCOMPLETE,
    FRAME_MALFORMED,
    NOT_CONNECTED,
    SERVER_ERROR,
    SESSION_DROPPED,
)
from embodiment.realtime.client_values import CloseReport
from embodiment.safe_reason import describe_exception


class _RealtimeIO:
    """Audio out, events in, shutdown (mixin of :class:`RealtimeEars`)."""

    # -- audio out ---------------------------------------------------------

    def send_audio(self, pcm: bytes) -> bool:
        """Queue one captured PCM16 frame. Non-blocking; never raises.

        ``False`` means the frame did not enter the queue: it was not bytes,
        the session is gone, or the queue was at its bound (in which case the
        oldest frames were dropped to make room, or — for a frame larger than
        the whole bound — this frame itself was refused).

        Before :meth:`connect` succeeds, valid audio is *buffered*, bounded, so
        a capture thread that starts first loses nothing.
        """
        if not isinstance(pcm, (bytes, bytearray, memoryview)):
            self._record(AUDIO_NOT_BYTES, f"send_audio got {type(pcm).__name__}", once=True)
            return False
        frame = bytes(pcm)
        if not frame:
            return True
        if self._lost or self._closed:
            self._record(NOT_CONNECTED, "audio arrived after the session ended", once=True)
            return False

        bound = max(0, int(self.config.max_queue_bytes))
        if len(frame) > bound:
            with self._lock:
                self._dropped_frames += 1
                self._dropped_bytes += len(frame)
            self._record(
                AUDIO_DROPPED,
                f"a {len(frame)}-byte frame exceeds the whole {bound}-byte bound",
                once=True,
            )
            return False

        dropped = 0
        with self._lock:
            self._queue.append(frame)
            self._queued_bytes += len(frame)
            while self._queued_bytes > bound and self._queue:
                oldest = self._queue.popleft()
                self._queued_bytes -= len(oldest)
                dropped += 1
                # Counted UNDER the lock. ``x += 1`` on an attribute is a
                # read-modify-write, so counting outside it silently loses
                # increments once more than one capture thread is feeding —
                # and a drop counter that under-reports is the silent
                # degradation this whole bound exists to make visible.
                self._dropped_frames += 1
                self._dropped_bytes += len(oldest)
        if dropped:
            self._record(
                AUDIO_DROPPED,
                f"send queue at its {bound}-byte bound; oldest frames discarded",
                once=True,
            )
            return False
        return True

    async def _drain_forever(self) -> None:
        """Send queued frames until the session ends. Owns no other state."""
        poll = max(0.001, float(self.config.poll_interval))
        while not self._closing:
            frame = None
            with self._lock:
                if self._queue:
                    frame = self._queue.popleft()
                    self._queued_bytes -= len(frame)
            if frame is None:
                await asyncio.sleep(poll)
                continue
            try:
                await self._ws.send(wire.encode_audio_append(frame))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001  # any transport fault ends the session
                # Recorded by _mark_lost, which is idempotent — the reader may
                # have noticed the same drop first.
                self._mark_lost(describe_exception(exc))
                return

    # -- events in ---------------------------------------------------------

    def _mark_lost(self, detail: str) -> None:
        """One record for one lost session, whoever noticed it first."""
        self._connected = False
        if self._closing or self._closed:
            return
        self._lost = True
        self._record(SESSION_DROPPED, f"session ended without a local close ({detail})", once=True)

    async def events(self) -> AsyncIterator[wire.ServerEvent]:
        """Yield decoded server events until the session ends.

        The stream *ends*; it never raises. A malformed frame is recorded and
        yielded as :class:`~embodiment.realtime.wire.MalformedEvent` so a host
        sees the gap rather than a silent skip, and the session continues. A
        server error event is recorded and yielded too: the server said it out
        loud, and swallowing it here would make this client the quiet one —
        recorded once per session, counted every time (``server_errors`` on
        :meth:`status`), since a lane that is down says so on every turn.
        """
        if not self._connected or self._ws is None:
            self._record(NOT_CONNECTED, "events requested with no live session", once=True)
            return
        try:
            async for raw in self._ws:
                self._last_event_at = time.monotonic()
                event = wire.decode_server_event(raw)
                if isinstance(event, wire.MalformedEvent):
                    self._record(FRAME_MALFORMED, event.reason, once=True)
                elif isinstance(event, wire.ServerError):
                    # Finding 15: a gateway with STT down says this once per
                    # turn. One record per session, the magnitude counted.
                    self._server_errors += 1
                    self._record(SERVER_ERROR, f"server error {event.code!r}", once=True)
                elif isinstance(event, wire.SessionCreated) and event.session_id:
                    self._session_id = event.session_id
                yield event
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  # any transport fault ends the stream
            # Recorded by _mark_lost below; the close reason is deliberately
            # NOT read off the exception — a server close reason is text this
            # client did not write and could carry anything, including speech.
            self._mark_lost(describe_exception(exc))
            return
        self._mark_lost("clean close by the peer")

    # -- shutdown ----------------------------------------------------------

    async def close(self, deadline: Optional[float] = None) -> CloseReport:
        """Shut the session down inside *deadline*. Idempotent; never raises.

        Reports what it left unfinished: frames still queued, bytes with them,
        whether the deadline fired and whether anything raised. Queued audio is
        **discarded**, not flushed — a shutdown that waits to push five seconds
        of stale audio into a socket is a shutdown that misses its deadline.

        A second call is a no-op reporting ``graceful`` — there was nothing
        left to fail. The first call's verdict is the one that meant something.
        """
        budget = float(deadline if deadline is not None else self.config.close_deadline)
        self._closing = True
        with self._lock:
            queued_frames = len(self._queue)
            queued_bytes = self._queued_bytes
            self._queue.clear()
            self._queued_bytes = 0

        if self._closed:
            return CloseReport(dropped_frames=self._dropped_frames)

        exceeded = False
        close_error = False
        started = time.monotonic()
        writer = self._writer
        if writer is not None:
            writer.cancel()
            exceeded, close_error = await self._reap_writer(writer, budget)
        if self._ws is not None:
            # Review finding 13 (PR #87): ONE budget bounds the whole close.
            # The socket gets what the writer left, never a second full
            # budget — a host waiting `close_bound + grace` would otherwise
            # see this take 2x its deadline.
            remaining = max(0.0, budget - (time.monotonic() - started))
            timed_out, failed = await self._close_socket(self._ws, remaining)
            exceeded = exceeded or timed_out
            close_error = close_error or failed

        self._connected = False
        self._closed = True
        self._writer = None
        self._ws = None
        if exceeded:
            self._record(CLOSE_INCOMPLETE, f"close did not finish inside {budget}s")
        return CloseReport(
            queued_frames=queued_frames,
            queued_bytes=queued_bytes,
            dropped_frames=self._dropped_frames,
            deadline_exceeded=exceeded,
            close_error=close_error,
        )

    async def _reap_writer(self, writer: "asyncio.Task[Any]", budget: float) -> tuple[bool, bool]:
        """Await the cancelled writer inside *budget*: ``(exceeded, close_error)``."""
        try:
            await asyncio.wait_for(asyncio.shield(_swallow(writer)), timeout=budget)
        except (asyncio.TimeoutError, TimeoutError):
            return True, False
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  # teardown answers to nobody
            # On the REPORT as well as the ledger: a host reading only the
            # return value must not be told this close went cleanly.
            self._record(
                CLOSE_INCOMPLETE,
                f"writer teardown raised {describe_exception(exc)}",
                once=True,
            )
            return False, True
        return False, False

    async def _close_socket(self, ws: Any, budget: float) -> tuple[bool, bool]:
        """Close the socket inside *budget*: ``(exceeded, close_error)``."""
        try:
            await asyncio.wait_for(ws.close(), timeout=budget)
        except (asyncio.TimeoutError, TimeoutError):
            return True, False
        except asyncio.CancelledError:
            raise
        except (OSError, RuntimeError) as exc:
            # An already-dead peer is a closed one, so this is not a second
            # SESSION_DROPPED — but it is still a close that did not run to
            # completion, and C3 says a host hears about it. `websockets`'
            # ConnectionClosed is an OSError subclass, so this is the
            # handler a vanished peer lands in.
            self._record(
                CLOSE_INCOMPLETE,
                f"socket close raised {describe_exception(exc)}",
                once=True,
            )
            return False, True
        return False, False


async def _swallow(task: "asyncio.Task[Any]") -> None:
    """Await a cancelled writer to completion so it is reaped, not left pending.

    Only :class:`asyncio.CancelledError` is absorbed, and only because it is
    the cancellation *this* module just issued — a caller's cancellation is a
    different event and must propagate. Any other fault reaches
    :meth:`RealtimeEars.close`, which records it: ``_drain_forever`` already
    catches everything it can name, so anything arriving here is a surprise and
    deserves to be written down rather than dropped.
    """
    # gather(return_exceptions=True) hands the writer's own CancelledError back
    # as a RESULT, while a cancellation of the awaiting task still propagates
    # through the await: the caller's cancel is never swallowed here.
    outcome = (await asyncio.gather(task, return_exceptions=True))[0]
    if isinstance(outcome, Exception):
        raise outcome
