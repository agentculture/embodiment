"""embodiment.daemon.app.dx.threads — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The threads. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from typing import Any

from embodiment.daemon.app.codes import (
    APP_EAR_RATE_UNKNOWN,
    APP_EARS_CLOSE_INCOMPLETE,
    APP_EARS_REDIALLED,
    APP_EARS_STREAM_ENDED,
    APP_EARS_THREAD_FAILED,
    APP_EARS_UNAVAILABLE,
    APP_STT_ERROR,
    APP_STT_FRAME_MALFORMED,
    APP_TURN_FAILED,
    _describe,
    _safe_name,
)
from embodiment.daemon.app.config import _EarsSession
from embodiment.daemon.app.names import _EARS_STEP_FRACTION
from embodiment.realtime import wire


class _ThreadsMixin:
    """DaemonApp: the threads."""

    # ── the threads ──────────────────────────────────────────────────────

    def _start_turn_thread(self) -> None:
        thread = threading.Thread(target=self._turn_worker, name="embodiment-turn", daemon=True)
        self._turn_thread = thread
        thread.start()

    def _turn_worker(self) -> None:
        while not self._worker_stop.is_set():
            try:
                heard = self._turn_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            except Exception as exc:  # noqa: BLE001  # a queue fault must not kill the worker
                self._record(APP_TURN_FAILED, _describe(exc))
                continue
            self._run_heard(heard)

    def _stop_turn_thread(self, deadline: float) -> bool:
        thread = self._turn_thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    def _ensure_ears_session(self, ear: str, endpoint: Any) -> None:
        """Dial a session that declares THIS ear's rate. Never raises.

        Decision 15 (issue #85): the session's ``input_sample_rate`` is what
        the attached endpoint says it delivers — 16 kHz native from the host
        array, 24 kHz from a browser ear — and this module never assumes
        either. The rate is part of the session's own URL, so it cannot be
        changed under a live session: a handover to an ear with a different
        rate RE-DIALS, which is why the client arrives here as a factory
        rather than as an object built before any ear existed.
        """
        rate = self._endpoint_rate(ear, endpoint)
        if self._ears is not None and rate == self._ears_rate:
            return
        if self._ears is not None:
            self._stop_ears_session(self._config.shutdown_deadline * _EARS_STEP_FRACTION)
            self._ears_redials += 1
            self._record(
                APP_EARS_REDIALLED,
                f"{self._ears_rate} Hz -> {rate} Hz for ear {ear}",
            )
        self._start_ears_session(rate)

    def _endpoint_rate(self, ear: str, endpoint: Any) -> int:
        """What this endpoint says it delivers. Never assumed, never raised."""
        try:
            rate = int(endpoint.sample_rate)
        except Exception as exc:  # noqa: BLE001  # an endpoint without the property
            self._record(APP_EAR_RATE_UNKNOWN, f"{_safe_name(ear)}: {_describe(exc)}")
            return int(wire.INPUT_SAMPLE_RATE)
        if rate <= 0:
            self._record(APP_EAR_RATE_UNKNOWN, f"{_safe_name(ear)}: {rate}")
            return int(wire.INPUT_SAMPLE_RATE)
        return rate

    def _start_ears_session(self, rate: int) -> None:
        """Build a client for *rate* and put it on its own thread. Never raises."""
        try:
            self._ears = self._ears_factory(rate)
        except Exception as exc:  # noqa: BLE001  # a factory is a seam, not a promise
            self._ears = None
            self._record(APP_EARS_UNAVAILABLE, f"factory: {_describe(exc)}")
            return
        self._ears_rate = rate
        self._tap.reset(rate)  # a new session's stream time starts at zero (d11)
        self._ears_sessions += 1
        session = _EarsSession(client=self._ears, rate=rate)
        self._publish(
            "state",
            {"component": "ears", "status": "dialling", "input_sample_rate": rate},
        )
        thread = threading.Thread(
            target=self._ears_main, args=(session,), name="embodiment-ears", daemon=True
        )
        session.thread = thread
        self._ears_session = session
        self._ears_thread = thread
        thread.start()

    def _stop_ears_session(self, deadline: float) -> bool:
        """Close the current session and reap its thread. Never raises.

        A thread that outlives *deadline* is recorded and left to finish on
        its own: it holds its session record, so whatever it closes on the
        way out is its own client and its own loop, not the next session's.
        """
        stopped = self._stop_ears(max(0.05, deadline))
        if not stopped:
            self._record(
                APP_EARS_CLOSE_INCOMPLETE,
                "the previous session's thread outlived the redial bound; it closes its own client",
            )
        self._ears_thread = None
        self._ears_loop = None
        self._ears_session = None
        return stopped

    def _is_current(self, session: _EarsSession) -> bool:
        """Whether *session* is still the one the app is listening through."""
        return self._ears_session is session

    def _ears_main(self, session: _EarsSession) -> None:
        loop = asyncio.new_event_loop()
        session.loop = loop
        if self._is_current(session):
            self._ears_loop = loop
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._listen(session))
        except Exception as exc:  # noqa: BLE001  # the ear may die; the daemon may not
            self._record(APP_EARS_THREAD_FAILED, _describe(exc))
        finally:
            try:
                loop.close()
            except Exception:  # noqa: BLE001  # a loop that will not close is counted, not raised
                self._record(APP_EARS_THREAD_FAILED, "event loop would not close")
            # Only OUR loop is cleared: after a redial this attribute names
            # the new session's loop, which is not this thread's to touch.
            if self._ears_loop is loop:
                self._ears_loop = None

    async def _listen(self, session: _EarsSession) -> None:
        ears = session.client
        try:
            connected = await ears.connect()
        except Exception as exc:  # noqa: BLE001  # the client promises False, not an exception
            self._record(APP_EARS_UNAVAILABLE, _describe(exc))
            return
        if self._stopping:
            # A stop that arrived while the handshake was in flight. Without
            # this the thread would go on to serve an event stream nobody is
            # going to close (found by a 2-in-25 flake on close(): the ears
            # step burned its whole slice joining a thread parked in
            # ``events()``), and the real client would leave its WebSocket
            # open behind it.
            await self._shut_ears_down(session)
            return
        if not connected:
            if self._is_current(session):
                self._ears_connected = False
            self._record(APP_EARS_UNAVAILABLE, "the gateway did not give us a session")
            self._publish("state", {"component": "ears", "status": "unavailable"})
            return
        if self._is_current(session):
            self._ears_connected = True
        self._publish("state", {"component": "ears", "status": "listening"})
        requested = False
        try:
            async for event in ears.events():
                if self._stopping:
                    break
                self._on_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  # any transport fault ends the stream
            self._record(APP_EARS_STREAM_ENDED, _describe(exc))
        finally:
            if self._is_current(session):
                self._ears_connected = False
            # ``closed`` is set by the daemon's own stop BEFORE the client is
            # asked to close (``_shut_ears_down``), so reading it here — before
            # this path sets it — tells a requested stop from a peer's.
            requested = session.closed.is_set()
            # Whatever ended the stream — a stop, a peer close, a transport
            # fault — the client is closed from inside its own loop, which is
            # the only thread that can close it gracefully.
            await self._shut_ears_down(session)
        if not self._stopping and not requested:
            self._record(APP_EARS_STREAM_ENDED, "the event stream ended; no reconnect in t15")
            self._publish("state", {"component": "ears", "status": "ended"})

    def _on_event(self, event: Any) -> None:
        """Classify ONE server event. Runs on the ears thread; never blocks on a turn."""
        try:
            if isinstance(event, wire.TranscriptionCompleted):
                with self._lock:
                    self._floor_taken = False
                    kept = self._utterance_kept.pop(event.item_id, None)
                if not (self._config.barge_decider and self._barge_transcript(event, kept)):
                    self.submit_transcript(event.text, kept=kept)
            elif isinstance(event, wire.SpeechStarted):
                # Who holds the floor, for a follow-up nobody asked for. Cleared
                # by speech_stopped or the transcription; a stuck flag only ever
                # silences follow-ups, never a reply (see _floor_held).
                with self._lock:
                    self._floor_taken = True
                    self._note_utterance_start(event)
                if self._config.barge_decider:
                    self._barge_onset(event)  # pause, then decide (off by default)
                else:
                    self._barge_in()
            elif isinstance(event, wire.SpeechStopped):
                with self._lock:
                    self._floor_taken = False
                self._keep_utterance(event)
                # The start of t21's measurement, taken where it happens.
                at_ms = getattr(event, "at_ms", None)
                with self._lock:
                    self._pending_eos = (
                        self._clock(),
                        time.time(),
                        at_ms if isinstance(at_ms, int) else None,
                    )
                if self._config.barge_decider:
                    self._barge_stopped(event)
            elif isinstance(event, wire.ServerError):
                self._record(APP_STT_ERROR, f"code={_safe_name(event.code)}")
            elif isinstance(event, wire.MalformedEvent):
                self._record(APP_STT_FRAME_MALFORMED, "a frame did not decode")
            elif isinstance(event, wire.SessionCreated):
                self._publish("state", {"component": "ears", "status": "session"})
            elif isinstance(event, wire.SessionClosed):
                self._record(APP_EARS_STREAM_ENDED, "the server closed the session")
        except Exception as exc:  # noqa: BLE001  # one bad event never ends the stream
            self._record(APP_EARS_THREAD_FAILED, _describe(exc))
