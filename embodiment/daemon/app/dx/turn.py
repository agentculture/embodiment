"""embodiment.daemon.app.dx.turn — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The turn. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from dataclasses import replace
from typing import Any, Optional

from embodiment.daemon.app.codes import (
    APP_CLOSED,
    APP_REPLY_TRUNCATED,
    APP_TRANSCRIPT_NOT_TEXT,
    APP_TURN_FAILED,
    APP_TURN_QUEUE_FULL,
    TRANSCRIPT_EMPTY,
    TRANSCRIPT_NOT_TEXT,
    _describe,
    _safe_name,
    classify_transcript,
)
from embodiment.daemon.app.config import TurnTiming, _Heard
from embodiment.daemon.app.models import _new_turn_ref
from embodiment.daemon.app.turn_helpers import (
    _actions_trace,
    _spoken_cut,
    _target_trace,
    _voice_final,
)
from embodiment.daemon.app.turns import _VoiceTurn
from embodiment.daemon.history import STAMP_GENERATED, TURN_REF_FIELD, stamp, stamps
from embodiment.perception import perceive
from embodiment.session import PERSONA_FIELD
from embodiment.turn import TurnResult


class _TurnMixin:
    """DaemonApp: the turn."""

    # ── the turn ─────────────────────────────────────────────────────────

    def submit_transcript(self, text: object, kept: Optional[dict] = None) -> bool:
        """Queue one heard utterance for the turn thread. Never blocks, never raises.

        This is where what the EAR delivered is counted, and where an empty
        commit stops: it never takes a slot in the bounded turn queue, so a
        quiet room cannot displace a real utterance under back-pressure.
        """
        if self._closed:
            self._record(APP_CLOSED, "transcript after close")
            return False
        kind = classify_transcript(text)
        if kind == TRANSCRIPT_NOT_TEXT:
            self._note_transcript(kind)
            self._record(APP_TRANSCRIPT_NOT_TEXT, _safe_name(type(text).__name__))
            return False
        self._note_transcript(kind)
        if kind == TRANSCRIPT_EMPTY:
            return False
        with self._lock:
            if isinstance(kept, dict) and "eos" in kept:
                eos = kept["eos"]  # a tracked segment's own (the barge-in decider)
            else:
                eos, self._pending_eos = self._pending_eos, None
        heard = _Heard(
            text=text,
            eos_at=eos[0] if eos else None,
            eos_wall=eos[1] if eos else None,
            eos_at_ms=eos[2] if eos else None,
            transcript_at=self._clock(),
            recording=(kept or {}).get("recording"),
            witnessed=(kept or {}).get("witnessed"),
            transcribed=time.time(),
        )
        try:
            self._turn_queue.put_nowait(heard)
        except queue.Full:
            with self._lock:
                self._turns_dropped += 1
            self._record(
                APP_TURN_QUEUE_FULL, f"{self._turn_queue.maxsize} already waiting", once=True
            )
            return False
        return True

    def _note_transcript(self, kind: str) -> None:
        """Count one delivered transcript, and say so on the bus. Never raises.

        An empty commit is **counted and published, never recorded**. Measured
        on the rig: in 60 s of the operator speaking, the server VAD committed
        15 turns and 7 of them came back with an empty transcript (breath and
        room noise, whisper returning nothing). That is the segmenter doing
        its job at roughly seven a minute while the room is quiet — writing it
        to the crash ledger would bury the things that actually went wrong
        under the sound of nobody talking.
        """
        with self._lock:
            if kind == TRANSCRIPT_EMPTY:
                self._empty_commits += 1
            elif kind == TRANSCRIPT_NOT_TEXT:
                self._transcripts_not_text += 1
            else:
                self._transcripts_received += 1
            counts = (self._transcripts_received, self._empty_commits)
        if kind != TRANSCRIPT_EMPTY:
            return
        self._publish(
            "state",
            {
                "component": "ears",
                "status": "empty-commit",
                "empty_commits": counts[1],
                "transcripts": counts[0],
            },
        )

    def run_turn(self, text: object) -> TurnResult:
        """ONE spoken turn, start to finish. Never raises; the daemon survives it.

        The ONE code path: the turn thread calls exactly this. It classifies
        through :func:`classify_transcript` exactly as
        :meth:`submit_transcript` does, so a direct caller cannot start a turn
        on something the ear path would have refused. The COUNTERS live at the
        ear's entry point, not here, so a queued transcript is counted once.
        """
        if self._closed:
            self._record(APP_CLOSED, "run_turn after close")
            return TurnResult(spoken="")
        kind = classify_transcript(text)
        if kind == TRANSCRIPT_NOT_TEXT:
            self._record(APP_TRANSCRIPT_NOT_TEXT, _safe_name(type(text).__name__))
            return TurnResult(spoken="")
        if kind == TRANSCRIPT_EMPTY:
            # Counted where it arrived (``submit_transcript``), not here, and
            # never recorded: an empty commit is not a fault.
            return TurnResult(spoken="")
        return self._run_heard(_Heard(text=text, transcript_at=self._clock()))

    def _run_heard(self, heard: _Heard) -> TurnResult:
        """The ONE turn path. Both entry points arrive here with their timings."""
        text = heard.text
        with self._lock:
            self._turns_in_flight += 1
            self._turn_serial += 1
            serial = self._turn_serial
        timing = TurnTiming(
            serial=serial,
            eos_at=heard.eos_at,
            eos_wall=heard.eos_wall,
            eos_at_ms=heard.eos_at_ms,
            transcript_at=heard.transcript_at,
        )
        self._tls.heard = heard
        try:
            return self._run_turn(text, serial, timing)
        except Exception as exc:  # noqa: BLE001  # a turn fault must not kill the daemon
            with self._lock:
                self._turns_failed += 1
            self._record(APP_TURN_FAILED, _describe(exc))
            self._note_timing(replace(timing, failed=True).derived())
            return TurnResult(spoken="")
        finally:
            self._tls.heard = None
            with self._lock:
                self._turns_in_flight -= 1

    def _run_turn(self, text: str, serial: int, timing: TurnTiming) -> TurnResult:
        """One voice turn: the reply starts at once; memory arrives as an event (t16).

        Recall no longer sits in front of the model. :class:`BackgroundRecall`
        starts it on its own job and asks for the reply immediately; when the
        memory lands it is taken up at the next sentence boundary — a reply
        regenerated with it before anything was spoken, a remainder generated
        for what is still unsaid, or (follow-ups configured) one follow-up after
        the reply. ``self._conversation`` keeps a typed turn from interleaving
        with this one's session writes.
        """
        with self._conversation, self._presence_busy():
            self._arrival_turns.operator_turn()  # a daemon-started turn in flight gives way
            return self._run_voice_turn(text, serial, timing)

    def _presence_busy(self) -> Any:
        """Hold Gwen's mesh row at ``thinking`` for a whole turn (review #2 of #122): her
        tools run between model steps, and per-completion gauging read ``idle`` there."""
        lane = self._mesh
        gauge = lane.presence if lane is not None else None
        return gauge.busy() if gauge is not None else contextlib.nullcontext()

    def _run_voice_turn(self, text: str, serial: int, timing: TurnTiming) -> TurnResult:
        self._publish("turn", {"phase": "heard", "step_count": 0})
        packet, record = perceive(text)
        spoken_in = packet.original if isinstance(packet.original, str) else text
        if getattr(record, "degraded", False):
            self._record("app-perception-degraded", "intake degraded")
        ref = _new_turn_ref()  # the voice transcript groups this turn's reply by it (D5)
        self._publish("transcript", {"role": "user", "text": spoken_in, TURN_REF_FIELD: ref})

        session = self._ensure_session()
        if session is not None:
            self._note_ask(session, spoken_in)
        persona_id, persona = self._session_persona(session)

        turn = _VoiceTurn(
            serial=serial,
            thread=threading.get_ident(),
            query=spoken_in,
            window=self._window(session),
            clock=self._clock_line(),
            persona_id=persona_id,
            persona=persona,
            target=self._turn_target(session, spoken=True, query=spoken_in),
            turn_ref=ref,
        )
        self._mesh_begin(turn, str(getattr(session, "session_id", "") or ""), None)
        with self._lock:
            self._voice_turn = turn
        self._publish("turn", {"phase": "thinking", "step_count": 0})
        self._spoken_turn_begin()
        try:
            outcome = self._recall_events.run_turn(spoken_in)
        finally:
            self._spoken_turn_end()
            self._end_voice_turn(turn)
        # No first completion came back (the turn path raised; BackgroundRecall
        # recorded it and voiced the never-silent fallback): a FAILED turn.
        failed = turn.result is None or turn.unavailable
        self._tally_turn(failed)

        final = _voice_final(turn.final_text, outcome)  # "" only for a chosen silence
        cut = _spoken_cut(final)
        if cut is not None:
            self._record(APP_REPLY_TRUNCATED, f"the voice speaks {cut[0]} of {cut[1]} characters")
        result = turn.result or TurnResult(spoken=final)
        result = replace(result, spoken=final, steps=max(result.steps, turn.steps))
        superseded = self._is_superseded(serial)
        unheard = superseded and not turn.handed  # dropped before a word reached the voice
        if unheard and final:
            self._publish_reply(final, superseded=True)  # still shown, marked
        if self._voice is not None:
            self._fold_voice(self._voice)
        timing = replace(
            timing,
            rendered_ids=turn.rendered_ids,
            reply_text_at=turn.reply_text_at,
            first_audio_at=turn.first_play_at,
            spoken_done_at=self._clock() if turn.voiced else None,
            superseded=superseded,
            failed=failed,
            **self._spoken_timing(turn, timing.eos_at, superseded),
        ).derived()

        self._write_turn_row(session, turn, result.spoken, final, timing)
        self._claims_after_voice(turn, final, unheard)
        self._publish(
            "turn",
            {"phase": "spoken", "step_count": result.steps, **timing.to_dict()},
        )
        self._note_timing(timing)
        return result

    def _write_turn_row(
        self, session: Any, turn: _VoiceTurn, spoken: str, final: str, timing: TurnTiming
    ) -> None:
        """The turn's transcript row. The record carries the timings, so a reader has the turn
        and its measurement in one place rather than two files to join. A chosen silence after
        the spoken stream already voiced words still gets its row (``silent_after_speech``);
        one with nothing voiced gets none, and fillers said on it are a ledger note instead."""
        logged = spoken if final else self._said_before_silence(turn)
        if not logged:
            if not final:
                self._fillers_before_silence(turn)
            return
        if session is None:
            return
        self._safely(
            lambda: session.add_assistant(
                logged,
                metadata={
                    **timing.to_dict(),
                    "timestamps": stamps(stamp(STAMP_GENERATED, time.time())),
                    PERSONA_FIELD: turn.persona_id,
                    **self._language_trace(turn.persona_id, turn.persona),
                    **_target_trace(turn.target, turn.translation),
                    **_actions_trace(turn),
                    **self._spoken_trace(turn),
                    **self._fillers_trace(turn),
                    **({} if final else {"silent_after_speech": True}),
                    TURN_REF_FIELD: turn.turn_ref,
                },
            ),
            APP_TURN_FAILED,
            "add_assistant",
        )
        self._fold_session(session)

    def _claims_after_voice(self, turn: "_VoiceTurn", final: str, unheard: bool) -> None:
        """Hand a spoken reply to the run-claim check (queued only: decided off this thread),
        unless it is empty or was superseded before a word of it was voiced; a failed turn's
        fixed text is left out by :meth:`_run_claims_after`."""
        if final and not unheard:
            self._run_claims_after(turn, final)

    def _end_voice_turn(self, turn: _VoiceTurn) -> None:
        """Clear *turn* as the live voice turn (if it still is) and close its mesh."""
        with self._lock:
            if self._voice_turn is turn:
                self._voice_turn = None
        self._mesh_end(turn)

    def _tally_turn(self, failed: bool) -> None:
        """Count one finished voice turn as failed or completed."""
        with self._lock:
            if failed:
                self._turns_failed += 1
            else:
                self._turns_completed += 1
