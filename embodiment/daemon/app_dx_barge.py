"""embodiment.daemon.app_dx_barge — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The room's utterances, barge-in and stopping the ears. Split out of
:mod:`embodiment.daemon.app` to keep each file under 400 lines: the methods moved here
unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

from embodiment.daemon.app_codes import (
    _EARS_CLOSE_GRACE_S,
    APP_BARGE_IN_STOP_TIMEOUT,
    APP_CAPTURE_FAILED,
    APP_EARS_CLOSE_INCOMPLETE,
    APP_EARS_THREAD_FAILED,
    APP_TURN_FAILED,
    BARGE_IN_STOP_BOUND_S,
    _describe,
)
from embodiment.daemon.app_config import _UTTERANCES_HELD, _EarsSession
from embodiment.daemon.app_names import _EARS_CLOSE_WAIT_SHARE, _EARS_LOOP_WAIT_SHARE
from embodiment.daemon.history import STAMP_WITNESSED, VIA_SPOKEN, stamp, stamps


class _BargeMixin:
    """DaemonApp: the room's utterances, barge-in and stopping the ears."""

    # ── the room's utterances, kept like clips (deviation d11) ───────────────

    def _note_utterance_start(self, event: Any) -> None:
        """Under the lock: remember an onset's stream time by item id (bounded)."""
        at_ms = getattr(event, "at_ms", None)
        if isinstance(at_ms, int):
            self._utterance_starts[event.item_id] = at_ms
            while len(self._utterance_starts) > _UTTERANCES_HELD:
                self._utterance_starts.pop(next(iter(self._utterance_starts)))

    def _keep_utterance(self, event: Any) -> None:
        """Cut the utterance from the tap and keep it; link it for its transcript.

        Operator, 2026-10-24: "room microphone - confirmed. We keep that as well as
        if sent as recording." Never raises: a cut that is not held (a stop with no
        onset, audio already trimmed) keeps nothing, and the turn runs as before.
        """
        with self._lock:
            start = self._utterance_starts.pop(event.item_id, None)
        cut = self._tap.cut(start, getattr(event, "at_ms", None))
        if cut is None:
            return
        wav, witnessed, duration = cut
        ref = self._recordings.save(
            wav,
            extension="wav",
            content_type="audio/wav",
            via=VIA_SPOKEN,
            duration_s=duration,
            timestamps=stamps(stamp(STAMP_WITNESSED, witnessed)),
        )
        with self._lock:
            self._utterance_kept[event.item_id] = {"recording": ref, "witnessed": witnessed}
            while len(self._utterance_kept) > _UTTERANCES_HELD:
                self._utterance_kept.pop(next(iter(self._utterance_kept)))

    def _barge_in(self) -> None:
        """Speech onset while we are talking: stop our own speaker. We own barge-in.

        An ears-only session never receives ``response.interrupted`` and lobes
        accepts ``aec_mode`` without acting on it, so this is the whole of the
        daemon's barge-in: on ``speech_started`` during playback, stop our own
        output. Measured on the rig after t7 round 5: the endpoint's
        ``stop_playback`` (close the player's stdin, ``SIGKILL`` it) takes
        **1 ms** and discarded 52320 queued samples — it was 1.3 s before that
        round, when the player was asked to terminate politely. The voice's
        own bookkeeping (dropping the pacing buffer, counting the discarded
        samples) is in-memory and runs after it, inside the 200 ms bound
        :data:`embodiment.voice.BARGE_IN_BOUND_S` states.

        Stopping the speaker is only half of it. Observed live: the operator
        barged in, Gwen started the turn for what he said, he began speaking
        AGAIN while senses was still generating — and that second
        ``speech_started`` had nothing to stop, because nothing was playing
        yet. The reply then arrived and played over him. So a
        ``speech_started`` that lands while a turn is IN FLIGHT supersedes
        that turn: see :meth:`_supersede_turn_in_flight`.
        """
        self._supersede_turn_in_flight()
        voice, endpoint = self._voice, self._ear_endpoint
        speaking = bool(getattr(voice, "speaking", False))
        playing = False
        if endpoint is not None:
            try:
                playing = bool(endpoint.playing)
            except Exception as exc:  # noqa: BLE001  # an endpoint probe is not trusted
                self._record(APP_CAPTURE_FAILED, f"playing: {_describe(exc)}")
        if voice is None or not (speaking or playing):
            return

        def stop_speaking() -> None:
            # No verdict, for the same reason as _reap_endpoints: a stop that
            # RAISED is recorded by _safely; this bound asks only whether it
            # RETURNED, and conflating the two would report a timeout for a
            # speaker that answered immediately with an error.
            self._safely(voice.on_speech_started, APP_TURN_FAILED, "barge-in")

        if not self._bounded(stop_speaking, BARGE_IN_STOP_BOUND_S):
            # The speaker did not stop in the time the VOICE says it needs.
            # Recorded and counted, and then we carry on: this runs on the
            # ears thread, and a thread parked on a device that will not
            # answer is a daemon that has stopped listening — a far worse
            # outcome than a reply that keeps playing for a moment. The turn
            # is already marked superseded, so the reply will not be spoken.
            with self._lock:
                self._barge_in_stop_timeouts += 1
            self._record(
                APP_BARGE_IN_STOP_TIMEOUT,
                f"the speaker did not stop inside {BARGE_IN_STOP_BOUND_S}s",
                once=True,
            )
        self._fold_voice(voice)

    def _supersede_turn_in_flight(self) -> None:
        """A turn whose reply must not be spoken, because the room moved on.

        Marks the turn that is currently between "transcript accepted" and
        "reply handed to the voice". When that reply comes back it is dropped
        rather than spoken, counted on ``status()["turns"]["superseded"]``,
        and published as a ``reply`` event carrying ``superseded: true`` so a
        dashboard can still show what she would have said.

        **Not undone.** If the commit that follows turns out to be empty —
        noise, breath, decision 14's seven-a-minute — the dropped reply is not
        resurrected: the operator's word is that a lost reply beats a late
        one, and an answer arriving after the room has moved on is the defect
        this exists to prevent, not a prize to be salvaged.
        """
        with self._lock:
            if self._turn_serial == 0 or self._turns_in_flight == 0:
                return
            if self._superseded_serial == self._turn_serial:
                return
            self._superseded_serial = self._turn_serial
            self._turns_superseded += 1
            count = self._turns_superseded
        self._publish("state", {"component": "turn", "status": "superseded", "superseded": count})

    async def _shut_ears_down(
        self, session: _EarsSession, deadline: Optional[float] = None
    ) -> None:
        """Close *session*'s ears from INSIDE their own loop. Idempotent; never raises.

        The ONE place ``ears.close`` is awaited. *deadline* is the bound the
        CLIENT is given, and it is the caller's business because the caller is
        the one waiting: :meth:`_stop_ears` passes the slice it will wait for,
        while the listening coroutine — which nobody is waiting on — passes
        the whole shutdown deadline. Measured on the rig before this was
        derived: the client was handed the full 5 s shutdown deadline while
        the outer wait was half the ears step's slice, so the outer timed out
        first and recorded ``app-ears-thread-failed: close: TimeoutError``
        against an ear that was closing perfectly well (CLAUDE.md lesson 1 —
        a clock sized against the wrong quantity becomes the measurement).

        ``session.close_done`` is set on the way out whichever path ran, so
        a waiter outside the loop never needs a future linked across it.
        """
        if session.closed.is_set():
            return
        session.closed.set()
        bound = deadline
        if bound is None:
            bound = self._ears_close_bound or self._config.shutdown_deadline
        try:
            report = await session.client.close(max(0.05, float(bound)))
        except Exception as exc:  # noqa: BLE001  # the client promises a report, not silence
            self._record(APP_EARS_THREAD_FAILED, f"close: {_describe(exc)}")
        else:
            if getattr(report, "graceful", True) is False:
                # The client's own report is what says whether the handshake
                # completed — not our clock running out on it.
                self._record(APP_EARS_CLOSE_INCOMPLETE, "the close handshake did not complete")
        finally:
            session.close_done.set()

    def _stop_ears(self, deadline: float) -> bool:
        """Tell the ear to stop and wait, bounded, for its thread. Never raises.

        The wait is on a plain :class:`threading.Event`, not on a future
        returned by ``run_coroutine_threadsafe``. That linkage is what put a
        20-line traceback into ``daemon.err`` on a live stop: cancelling the
        wrapper after its loop had closed made ``concurrent.futures`` call
        ``call_soon_threadsafe`` on a closed loop, and the resulting
        ``RuntimeError: Event loop is closed`` is printed by the futures
        machinery from a callback no caller can catch. Nothing is linked
        across the loop boundary now — the coroutine is created ON the loop
        thread, and the only thing crossing back is an event being set.

        Three further guards, each for a way this step was measured burning
        its whole slice for nothing:

        * a thread that has already finished needs nothing scheduled;
        * a loop that is not running never runs what is scheduled on it, so
          it is checked first and the schedule is skipped; and
        * the wait for the close takes only a share of the slice, so the join
          afterwards still has time to observe the thread finishing.
        """
        session = self._ears_session
        thread = self._ears_thread
        if session is None or thread is None or not thread.is_alive():
            return True
        loop = self._await_ears_loop(deadline)
        close_bound = max(0.05, deadline * _EARS_CLOSE_WAIT_SHARE)
        if (
            loop is not None
            and loop.is_running()
            and not loop.is_closed()
            and not session.closed.is_set()
            and self._schedule_ears_close(session, loop, close_bound)
        ):
            # Strictly longer than what the client itself was given, so a
            # client answering inside its own bound always wins the race
            # against this wait.
            session.close_done.wait(timeout=close_bound + _EARS_CLOSE_GRACE_S)
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    def _schedule_ears_close(
        self, session: _EarsSession, loop: asyncio.AbstractEventLoop, bound: float
    ) -> bool:
        """Ask the ears loop to close its client, from its own thread. Never raises.

        The coroutine is built inside the callback, on the loop's thread, so a
        loop that closes before the callback runs leaves no un-awaited
        coroutine behind and nothing to cancel.
        """

        def spawn() -> None:
            loop.create_task(self._shut_ears_down(session, bound))

        try:
            loop.call_soon_threadsafe(spawn)
        except RuntimeError:
            # The loop closed between the check and here, which means the
            # listener's own finally has already closed the ear.
            return False
        return True

    def _await_ears_loop(self, deadline: float) -> Optional[asyncio.AbstractEventLoop]:
        """The ears loop, waiting a slice of *deadline* for the thread to make one.

        ``start()`` immediately followed by ``close()`` used to find the loop
        absent, skip the close entirely, and then join a thread that was only
        just getting going — so the ear was never told to stop. A bounded
        wait closes that window from this side; :meth:`_listen`'s own
        ``_stopping`` check closes it from the other.
        """
        thread = self._ears_thread
        if thread is None or not thread.is_alive():
            return self._ears_loop
        limit = self._clock() + max(0.05, deadline) * _EARS_LOOP_WAIT_SHARE
        while self._ears_loop is None and self._clock() < limit:
            time.sleep(0.005)
        return self._ears_loop
