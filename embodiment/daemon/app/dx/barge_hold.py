"""embodiment.daemon.app.dx.barge_hold — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The barge-in decider (:mod:`embodiment.daemon.barge_decider`, off by default). With the
switch on, a ``speech_started`` while Gwen speaks, or while a reply is being generated, through
an endpoint that can pause changes nothing at once: the segment is tracked. Its transcript and
the gateway's decider say whether it was a barge-in (today's stop and supersede,
:meth:`_barge_in`, and the words become a turn) or not (nothing happens; the segment is kept
as dropped). A segment still going after :data:`~embodiment.daemon.barge_decider.ONSET_BOUND_S`
pauses her (and holds a reply's next sentence) until it is decided.

Exactly one of a bound and the transcript owns a segment: each claims it under the app's lock
in the same hold as its check (review of PR 141, S1). Every failure on the way, a timer that
cannot start, a decision that cannot be queued or raises, ends in a barge-in. Every path runs
on the ears thread, a timer thread or the one decision thread, and never raises.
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
    classify_transcript,
)
from embodiment.daemon.app.dx.barge_lane import DecisionLane, start_timer
from embodiment.daemon.barge_decider import BargeHold, HeldSegment

#: Sentences handed to the voice, newest last, for the decider's GWEN_SAYING block.
_SAID_HELD = 256
_SUSTAINED, _SPEECH, _TRANSCRIPT = "sustained", "speech", "transcript"


def _pausable(endpoint: Any) -> bool:
    return callable(getattr(endpoint, "pause_playback", None)) and callable(
        getattr(endpoint, "resume_playback", None)
    )


def _deciding(hold: BargeHold, item: str) -> bool:
    """Whether a segment with *item* is being decided (its second transcript is swallowed)."""
    return any(s.item_id == item and s.deciding for s in hold.segments.values())


class _BargeHoldMixin:
    """DaemonApp: track an onset, decide on its transcript; pause only for sustained speech."""

    def _init_barge_hold(self, decider: Any) -> None:
        self._barge = barge_module.BargeCounters(
            self._config.barge_decider, self._config.barge_decider_valid, decider
        )
        self._barge_hold: Optional[BargeHold] = None
        self._barge_keys = 0
        #: The reply being spoken (a counter advanced wherever a new reply starts speaking,
        #: review S3), the one a resume happened in, and the last speaker's key.
        self._barge_reply = 0
        self._barge_no_pause_reply = -1
        self._barge_reply_key: Any = None
        self._barge_said: deque[tuple[int, str]] = deque(maxlen=_SAID_HELD)
        #: Set while nothing holds the floor; cleared while a sustained segment pauses her.
        self._barge_floor = threading.Event()
        self._barge_floor.set()
        self._barge_spawn: Callable[[Callable[[], None]], object] = DecisionLane()
        self._barge_timer: Callable[[float, Callable[[], None]], object] = start_timer

    def _barge_decider_status(self) -> dict[str, Any]:
        return self._barge.status()

    # -- what she says -----------------------------------------------------------------

    def _barge_note_spoken(self, sentence: str, turn: Any = None) -> None:
        """One sentence handed to the voice. A sentence from another speaker (another voice
        turn, or with no turn another thread), or one with no turn while she is silent, starts a
        new reply. A voice turn is one reply whichever thread speaks it (the spoken stream's
        speaker and the turn's own sentence loop, 0.30.0)."""
        if not self._config.barge_decider or not isinstance(sentence, str):
            return
        serial = getattr(turn, "serial", None)
        key = ("turn", serial) if turn is not None else (threading.get_ident(), None)
        quiet = turn is None and not self._barge_sounding(self._voice, self._ear_endpoint)
        with self._lock:
            if key != self._barge_reply_key or quiet:
                self._barge_reply += 1
                self._barge_reply_key = key
            self._barge_said.append((self._barge_reply, sentence))

    def _barge_said_text(self) -> str:
        """Under the lock: the sentences of the reply being spoken, the end kept."""
        said = " ".join(text for at, text in self._barge_said if at == self._barge_reply)
        return said[-barge_module.SAID_MAX_CHARS :]

    def _barge_floor_wait(self, turn: Any = None) -> bool:
        """Before a sentence: wait (bounded) while a sustained segment holds the floor; whether
        the voice turn was superseded meanwhile (then the sentence is not spoken)."""
        if not self._config.barge_decider or self._barge_floor.is_set():
            return False
        limit = self._clock() + barge_module.FLOOR_WAIT_S
        while not self._barge_floor.wait(0.1):
            if self._stopping or self._closed or self._clock() >= limit:
                break
        return turn is not None and self._is_superseded(turn.serial)

    def _barge_sounding(self, voice: Any, endpoint: Any) -> bool:
        """Whether Gwen is speaking (the voice) or still sounding (the endpoint)."""
        if bool(getattr(voice, "speaking", False)):
            return True
        try:
            return bool(endpoint is not None and endpoint.playing)
        except Exception as exc:  # noqa: BLE001  # an endpoint probe is not trusted
            self._record(APP_TURN_FAILED, f"playing: {_describe(exc)}")
            return False

    def _barge_generating(self) -> bool:
        with self._lock:
            return self._turns_in_flight > 0 and self._superseded_serial != self._turn_serial

    # -- the wire events ---------------------------------------------------------------

    def _heard_onset(self, event: Any) -> None:
        """``speech_started``: switch off, today's barge-in; on, track the segment."""
        if self._config.barge_decider:
            self._barge_onset(event)
        else:
            self._barge_in()

    def _heard_stop(self, event: Any) -> None:
        """``speech_stopped``: switch on, a tracked segment carries its own end of speech."""
        if self._config.barge_decider:
            self._barge_stopped(event)

    def _heard_transcript(self, event: Any, kept: Optional[dict]) -> None:
        """A transcript: a turn, unless the switch is on and it is a tracked segment's."""
        if not (self._config.barge_decider and self._barge_transcript(event, kept)):
            self.submit_transcript(event.text, kept=kept)

    def _barge_onset(self, event: Any) -> None:
        voice, endpoint = self._voice, self._ear_endpoint
        sounding = voice is not None and self._barge_sounding(voice, endpoint)
        generating = not sounding and self._barge_generating()
        if self._closed or not (sounding or generating):
            self._barge_in()  # nothing to protect: today's path
            return
        if not _pausable(endpoint):
            self._barge.count("onsets_not_pausable")
            self._barge_in()
            return
        self._barge.count("onsets_while_speaking" if sounding else "onsets_while_generating")
        segment = HeldSegment(str(getattr(event, "item_id", "") or ""), self._clock())
        with self._lock:
            hold = self._barge_hold
            if hold is None or hold.endpoint is not endpoint:
                hold = BargeHold(serial=self._barge_reply, endpoint=endpoint)
                self._barge_hold = hold
            self._barge_keys += 1
            hold.segments[f"{self._barge_keys}:{segment.item_id}"] = segment
            self._barge_forget_oldest(hold)
        self._barge_arm(hold, segment, barge_module.ONSET_BOUND_S, _SUSTAINED)

    def _barge_forget_oldest(self, hold: BargeHold) -> None:
        """Under the lock: past the cap, the oldest segment that holds nothing is forgotten."""
        while len(hold.segments) > barge_module.SEGMENTS_HELD:
            key = next((k for k, s in hold.segments.items() if not (s.paused or s.deciding)), None)
            if key is None:
                return
            del hold.segments[key]

    def _barge_stopped(self, event: Any) -> None:
        """The segment's stop: its own end of speech moves onto it, and its transcript bound
        starts (review N3: another segment's eos is never taken for it)."""
        item = str(getattr(event, "item_id", "") or "")
        with self._lock:
            hold = self._barge_hold
            segment = hold.find(item, unstopped=True) if hold is not None else None
            if segment is None:
                return
            segment.stopped_at = self._clock()
            segment.eos, self._pending_eos = self._pending_eos, None
        self._barge_arm(hold, segment, barge_module.TRANSCRIPT_BOUND_S, _TRANSCRIPT)

    def _barge_transcript(self, event: Any, kept: Optional[dict]) -> bool:
        """A tracked segment's transcript: claimed and decided here (``True``); not tracked
        (``False``). A second transcript for a segment being decided is swallowed."""
        item = str(getattr(event, "item_id", "") or "")
        with self._lock:
            hold = self._barge_hold
            segment = hold.find(item) if hold is not None else None
            if segment is None:
                return hold is not None and _deciding(hold, item)
            segment.deciding = True
            said = self._barge_said_text()
        carried = {**(kept or {}), "eos": segment.eos}
        text = event.text
        if classify_transcript(text) != TRANSCRIPT_SPEECH:
            self.submit_transcript(text, kept=carried)  # counted as an empty commit, no turn
            self._barge.decided(segment.onset_at, self._clock())
            self._barge_settle(hold, segment, barge_module.WHY_EMPTY, None, carried, "")
            return True
        try:
            self._barge_spawn(lambda: self._barge_decide(hold, segment, (said, text), carried))
        except Exception as exc:  # noqa: BLE001  # no decision can run: a barge-in (N2)
            self._barge_fail(f"queue: {_describe(exc)}")
            self._barge_conclude(hold, segment, True, None, (text, carried))
        return True

    # -- the bounds --------------------------------------------------------------------

    def _barge_arm(self, hold: BargeHold, segment: HeldSegment, delay: float, stage: str) -> None:
        try:
            self._barge_timer(delay, lambda: self._barge_expire(hold, segment, stage))
        except Exception as exc:  # noqa: BLE001  # nothing would end the segment: a barge-in
            self._barge_fail(f"bound: {_describe(exc)}")
            if self._barge_claim(hold, segment):
                self._barge_take_over(hold)

    def _barge_claim(self, hold: BargeHold, segment: HeldSegment) -> bool:
        """Take *segment* out of *hold* unless a transcript already claimed it. Only one of a
        bound and the transcript ever gets it (review S1)."""
        with self._lock:
            key = hold.key_of(segment)
            if key is None or segment.deciding:
                return False
            del hold.segments[key]
            return True

    def _barge_expire(self, hold: BargeHold, segment: HeldSegment, stage: str) -> None:
        if self._closed:
            return
        with self._lock:
            if hold.key_of(segment) is None or segment.deciding:
                return
            stopped = segment.stopped_at is not None
        if stage == _SUSTAINED:
            if not stopped:
                self._barge_sustained(hold, segment)
            return
        if stage == _SPEECH and stopped:
            return
        if not (segment.paused or stage == _SPEECH):
            if self._barge_claim(hold, segment):  # no transcript, and she never stopped
                self._barge.count("transcripts_missing")
            return
        if self._barge_claim(hold, segment):
            self._barge.count("bound_expiries")
            self._barge.decided(segment.onset_at, self._clock())
            self._barge_take_over(hold)

    def _barge_sustained(self, hold: BargeHold, segment: HeldSegment) -> None:
        """Still going after the onset bound: pause her and hold the floor, once a reply."""
        with self._lock:
            if self._barge_no_pause_reply == self._barge_reply:
                return  # resumed once in this reply: decided, never paused again
            segment.paused = True
            pause = not hold.paused
            hold.paused = True
            self._barge_floor.clear()
        if pause:
            self._safely(hold.endpoint.pause_playback, APP_TURN_FAILED, "barge pause")
            self._barge.count("pauses")
            self._publish("state", {"component": "voice", "status": "paused"})
        self._barge_arm(hold, segment, barge_module.SPEECH_BOUND_S, _SPEECH)

    # -- the decision ------------------------------------------------------------------

    def _barge_decide(
        self, hold: BargeHold, segment: HeldSegment, words: tuple[str, str], kept: dict
    ) -> None:
        """On the decision thread: ask, then stop her (and run the turn) or let her be. Any
        failure here is a barge-in (review of PR 141)."""
        if self._closed:
            return
        said, text = words
        try:
            barge, probability = self._barge_judge(segment, said, text)
        except Exception as exc:  # noqa: BLE001  # a failed decision is a barge-in
            self._barge_fail(f"decision: {_describe(exc)}")
            barge, probability = True, None
        try:
            self._barge_conclude(hold, segment, barge, probability, (text, kept))
        except Exception as exc:  # noqa: BLE001  # the decision thread never raises out
            self._record(APP_TURN_FAILED, f"barge conclude: {_describe(exc)}")

    def _barge_judge(self, segment: HeldSegment, said: str, text: str) -> tuple[bool, Any]:
        answer = barge_module.ask(self._barge.decider, said, text)
        self._barge.decided(segment.onset_at, self._clock())
        if answer.code:
            self._barge.failed(answer.code)
            self._record(answer.code, "barge-in decision; taken as a barge-in", source="barge")
            return True, None
        probability = float((answer.probabilities or {})[barge_module.ADDRESSED])
        barge = probability >= barge_module.BARGE_THRESHOLD
        self._barge.answered(probability, barge)
        return barge, probability

    def _barge_fail(self, reason: str) -> None:
        self._barge.failed(barge_module.BARGE_DECISION_FAILED)
        self._record(barge_module.BARGE_DECISION_FAILED, reason, source="barge")

    def _barge_conclude(
        self,
        hold: BargeHold,
        segment: HeldSegment,
        barge: bool,
        probability: Optional[float],
        heard: tuple[str, dict],
    ) -> None:
        text, kept = heard
        if not segment.paused:
            self._barge.count("decided_while_speaking")
        if not barge:
            self._barge_settle(hold, segment, barge_module.WHY_NOT_FOR_HER, probability, kept, text)
            return
        with self._lock:
            key = hold.key_of(segment)
            if key is not None:
                del hold.segments[key]
        self._barge_take_over(hold)
        self.submit_transcript(text, kept=kept)

    def _barge_take_over(self, hold: BargeHold) -> None:
        """A barge-in: end the hold, then today's stop and supersede, once per hold. On a hold
        that is no longer current only the words are submitted (review S2)."""
        with self._lock:
            if self._barge_hold is not hold:
                return
            self._barge_hold = None
            self._barge_floor.set()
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
        """A segment that is not a turn: kept as dropped; she resumes when none holds her."""
        with self._lock:
            key = hold.key_of(segment)
            if key is not None:
                del hold.segments[key]
            current = self._barge_hold is hold
            resume = current and hold.paused and not hold.pausing()
            if resume:
                hold.paused = False
                self._barge_no_pause_reply = self._barge_reply
                self._barge_floor.set()
            if current and not hold.segments:
                self._barge_hold = None
        recording = kept.get("recording") if isinstance(kept, dict) else None
        record = self._barge.note_dropped(why, probability, recording)
        if text:  # an empty segment is counted, never written (review N6)
            self._barge_log_dropped(text, record)
        if not resume:
            return
        self._safely(hold.endpoint.resume_playback, APP_TURN_FAILED, "barge resume")
        self._barge.count(
            "resumes_after_empty" if why == barge_module.WHY_EMPTY else "resumes_after_decision"
        )
        self._publish("state", {"component": "voice", "status": "resumed", "why": why})

    def _barge_log_dropped(self, text: str, record: dict) -> None:
        """The dropped words' row in the session's transcript log, for the owner's audit."""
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
