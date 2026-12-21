"""embodiment.daemon.app.dx.barge_hold — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The barge-in decider (:mod:`embodiment.daemon.barge_decider`, off by default): with the switch
on, a ``speech_started`` while Gwen speaks through an endpoint that can pause pauses her and
holds the turn in flight; the segment's transcript, and the gateway's decider on it, say
whether it was a barge-in (today's stop and supersede, :meth:`_barge_in`) or not (she
resumes, and the segment is recorded as dropped and never becomes a turn). Every path here
runs on the ears thread, a timer thread or a decision thread, and never raises.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable, Optional

from embodiment.daemon import barge_decider as barge_module
from embodiment.daemon.app.codes import (
    APP_TURN_FAILED,
    TRANSCRIPT_SPEECH,
    _describe,
    _spawn_daemon_thread,
    classify_transcript,
)
from embodiment.daemon.barge_decider import BargeHold, HeldSegment

#: Sentences handed to the voice, newest last, for the decider's GWEN_SAYING block.
_SAID_HELD = 64
_ONSET, _TRANSCRIPT = "onset", "transcript"


def _start_timer(delay: float, job: Callable[[], None]) -> object:
    """The default bound timer: one daemon timer thread per armed bound."""
    timer = threading.Timer(delay, job)
    timer.daemon = True
    timer.start()
    return timer


def _pausable(endpoint: Any) -> bool:
    return callable(getattr(endpoint, "pause_playback", None)) and callable(
        getattr(endpoint, "resume_playback", None)
    )


class _BargeHoldMixin:
    """DaemonApp: pause at a speech onset, decide on its transcript, resume or stop."""

    def _init_barge_hold(self, decider: Any) -> None:
        self._barge = barge_module.BargeCounters(
            self._config.barge_decider, self._config.barge_decider_valid, decider
        )
        self._barge_hold: Optional[BargeHold] = None
        self._barge_no_pause_serial = -1
        self._barge_said: deque[tuple[int, str]] = deque(maxlen=_SAID_HELD)
        self._barge_spawn: Callable[[Callable[[], None]], object] = _spawn_daemon_thread
        self._barge_timer: Callable[[float, Callable[[], None]], object] = _start_timer

    def _barge_decider_status(self) -> dict[str, Any]:
        return self._barge.status()

    def _barge_note_spoken(self, sentence: str) -> None:
        """One sentence handed to the voice: what the decider is told she was saying."""
        if self._config.barge_decider and isinstance(sentence, str):
            with self._lock:
                self._barge_said.append((self._turn_serial, sentence))

    def _barge_said_text(self) -> str:
        """Under the lock: the sentences of the newest reply handed to the voice."""
        if not self._barge_said:
            return ""
        serial = self._barge_said[-1][0]
        return " ".join(text for at, text in self._barge_said if at == serial)

    def _barge_sounding(self, voice: Any, endpoint: Any) -> bool:
        """Whether Gwen is speaking (the voice) or still sounding (the endpoint)."""
        if bool(getattr(voice, "speaking", False)):
            return True
        try:
            return bool(endpoint is not None and endpoint.playing)
        except Exception as exc:  # noqa: BLE001  # an endpoint probe is not trusted
            self._record(APP_TURN_FAILED, f"playing: {_describe(exc)}")
            return False

    # -- the wire events ---------------------------------------------------------------

    def _heard_onset(self, event: Any) -> None:
        """``speech_started``: switch off, today's barge-in; on, pause and decide."""
        if self._config.barge_decider:
            self._barge_onset(event)
        else:
            self._barge_in()

    def _heard_stop(self, event: Any) -> None:
        """``speech_stopped``: switch on, the held segment's transcript bound starts."""
        if self._config.barge_decider:
            self._barge_stopped(event)

    def _heard_transcript(self, event: Any, kept: Optional[dict]) -> None:
        """A transcript: a turn, unless the switch is on and it is a held segment's."""
        if not (self._config.barge_decider and self._barge_transcript(event, kept)):
            self.submit_transcript(event.text, kept=kept)

    def _barge_onset(self, event: Any) -> None:
        """``speech_started`` with the switch on: pause and hold, or today's barge-in."""
        voice, endpoint = self._voice, self._ear_endpoint
        if voice is None or not self._barge_sounding(voice, endpoint):
            self._barge_in()  # not speaking: today's path (a turn in flight is superseded)
            return
        self._barge.count("onsets_while_speaking")
        if not _pausable(endpoint):
            self._barge.count("onsets_not_pausable")
            self._barge_in()
            return
        segment = HeldSegment(str(getattr(event, "item_id", "") or ""), self._clock())
        with self._lock:
            serial = self._turn_serial
            hold = self._barge_hold
            if hold is None or hold.endpoint is not endpoint:
                hold = BargeHold(serial=serial, endpoint=endpoint)
                self._barge_hold = hold
            hold.segments[segment.item_id] = segment
            pause = not hold.paused and self._barge_no_pause_serial != serial
            hold.paused = hold.paused or pause
        if pause:
            self._safely(endpoint.pause_playback, APP_TURN_FAILED, "barge pause")
            self._barge.count("pauses")
            self._publish("state", {"component": "voice", "status": "paused"})
        self._barge_arm(segment, barge_module.ONSET_BOUND_S, _ONSET)

    def _barge_stopped(self, event: Any) -> None:
        """``speech_stopped``: the onset bound is over; the transcript bound starts."""
        item = str(getattr(event, "item_id", "") or "")
        with self._lock:
            hold = self._barge_hold
            segment = hold.segments.get(item) if hold is not None else None
            if segment is None or segment.stopped_at is not None:
                return
            segment.stopped_at = self._clock()
        self._barge_arm(segment, barge_module.TRANSCRIPT_BOUND_S, _TRANSCRIPT)

    def _barge_transcript(self, event: Any, kept: Optional[dict]) -> bool:
        """A held segment's transcript: decided here (``True``), or not held (``False``)."""
        item = str(getattr(event, "item_id", "") or "")
        with self._lock:
            hold = self._barge_hold
            segment = hold.segments.get(item) if hold is not None else None
            if hold is None or segment is None or segment.deciding:
                return False
            segment.deciding = True
            said = self._barge_said_text()
        text = event.text
        if classify_transcript(text) != TRANSCRIPT_SPEECH:
            self.submit_transcript(text, kept=kept)  # counted as an empty commit, no turn
            self._barge.decided(segment.onset_at, self._clock())
            self._barge_settle(hold, segment, barge_module.WHY_EMPTY, None, kept, "")
            return True
        self._barge_spawn(lambda: self._barge_decide(hold, segment, (said, text), kept))
        return True

    # -- the bounds and the decision -----------------------------------------------------

    def _barge_arm(self, segment: HeldSegment, delay: float, stage: str) -> None:
        try:
            self._barge_timer(delay, lambda: self._barge_expire(segment, stage))
        except Exception as exc:  # noqa: BLE001  # no timer: the transcript still decides
            self._record(APP_TURN_FAILED, f"barge bound: {_describe(exc)}")

    def _barge_expire(self, segment: HeldSegment, stage: str) -> None:
        """A bound ran out with nothing to decide on: a barge-in (the safe direction)."""
        with self._lock:
            hold = self._barge_hold
            if hold is None or hold.segments.get(segment.item_id) is not segment:
                return
            if segment.deciding or (stage == _ONSET and segment.stopped_at is not None):
                return
        self._barge.count("bound_expiries")
        self._barge.decided(segment.onset_at, self._clock())
        self._barge_take_over(hold)

    def _barge_decide(
        self, hold: BargeHold, segment: HeldSegment, words: tuple[str, str], kept: Any
    ) -> None:
        """On a decision thread: ask, then stop her (and run the turn) or resume her."""
        try:
            said, text = words
            answer = barge_module.ask(self._barge.decider, said, text)
            self._barge.decided(segment.onset_at, self._clock())
            probability: Optional[float] = None
            if answer.code:
                self._barge.failed(answer.code)
                self._record(answer.code, "barge-in decision; taken as a barge-in", source="barge")
                barge = True
            else:
                probability = float((answer.probabilities or {})[barge_module.ADDRESSED])
                barge = probability >= barge_module.BARGE_THRESHOLD
                self._barge.answered(probability, barge)
            if barge:
                self._barge_take_over(hold)
                self.submit_transcript(text, kept=kept)
                return
            why = barge_module.WHY_NOT_FOR_HER
            self._barge_settle(hold, segment, why, probability, kept, text)
        except Exception as exc:  # noqa: BLE001  # a decision thread never raises out
            self._record(APP_TURN_FAILED, f"barge decision: {_describe(exc)}")

    def _barge_take_over(self, hold: BargeHold) -> None:
        """A barge-in: end the hold, then today's stop and supersede."""
        with self._lock:
            if self._barge_hold is hold:
                self._barge_hold = None
        self._barge_in()
        if hold.paused:
            # A paused endpoint with nothing left to play reads not playing, so the stop
            # above may have skipped it; this stop also ends its pause. Never raises.
            self._safely(hold.endpoint.stop_playback, APP_TURN_FAILED, "barge stop")

    def _barge_settle(
        self,
        hold: BargeHold,
        segment: HeldSegment,
        why: str,
        probability: Optional[float],
        kept: Any,
        text: str,
    ) -> None:
        """A segment that is not a turn: kept as dropped; she resumes when none is left."""
        with self._lock:
            current = self._barge_hold is hold
            if hold.segments.get(segment.item_id) is segment:
                del hold.segments[segment.item_id]
            resume = current and hold.paused and not hold.segments
            if current and not hold.segments:
                self._barge_hold = None
            if resume:
                self._barge_no_pause_serial = self._turn_serial
        recording = (kept or {}).get("recording") if isinstance(kept, dict) else None
        record = self._barge.note_dropped(why, probability, recording)
        self._barge_log_dropped(text, record)
        if not resume:
            return
        self._safely(hold.endpoint.resume_playback, APP_TURN_FAILED, "barge resume")
        self._barge.count(
            "resumes_after_empty" if why == barge_module.WHY_EMPTY else "resumes_after_decision"
        )
        self._publish("state", {"component": "voice", "status": "resumed", "why": why})

    def _barge_log_dropped(self, text: str, record: dict) -> None:
        """The dropped segment's row in the session's transcript log, for the owner's audit."""
        with self._lock:
            session = self._session
        log = getattr(session, "transcript", None)
        if log is not None:
            self._safely(
                lambda: log.write(barge_module.HEARD_ROLE, text, barge=record),
                APP_TURN_FAILED,
                "barge log",
            )
        self._publish("state", {"component": "barge", "status": "dropped", "why": record["why"]})
