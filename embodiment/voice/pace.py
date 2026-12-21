"""embodiment.voice.pace — Voice's real-time pacing of the feature trace.

Moved out of :mod:`embodiment.voice` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Feeding is paced in real time (round 2, defect 1)
----------------------------------------------------
Round 1 fed the :class:`~embodiment.audio.features.FeatureExtractor` the
instant :meth:`~embodiment.audio.endpoint.AudioEndpoint.play` was CALLED. That
is correct for a fake player that "plays" synchronously in the caller's own
call, and WRONG for any real endpoint (the whole point of
:meth:`~embodiment.audio.endpoint.AudioEndpoint.play`'s own contract: "never
blocks" — see :mod:`embodiment.audio.endpoint`): ``play()`` queues and
returns at once, the audio actually sounds later, and a barge-in shortly
after can discard everything that was ever queued. Measured against a
queueing double shaped like ``HostEndpoint``: three 1 s sentences queued and
fed in 6 ms, then a barge-in discarded all 72000 samples — yet the trace
still said 3 s had been spoken. That is exactly the case criterion 3 exists
for ("reflects what was actually spoken"), and it was false whenever a
barge-in happened.

Fixed by decoupling QUEUEING from TRACING: :meth:`Voice.speak` still queues a
sentence to the endpoint (and returns) as soon as synthesis and ``play()``
succeed, but the bytes handed to ``play`` are appended to an internal pacing
buffer instead of being fed immediately. ONE background thread
(:meth:`Voice._pace_worker`, lazily started, owned entirely by this class)
drains that buffer :data:`PACE_SLICE_BYTES` (:data:`PACE_SLICE_S` = 20 ms) at
a time, sleeping :data:`PACE_SLICE_S` between slices, feeding each slice to
the extractor as it goes — so :attr:`Voice.feature_frames` tracks what a
listener would actually have heard by now, to within one slice, not what was
merely queued. It only feeds while :attr:`~embodiment.audio.endpoint.AudioEndpoint.playing`
reads ``True`` (a transient ``False`` pauses rather than drops — see
:meth:`Voice._pace_tick` — bounded by :data:`PACE_STALL_TICKS` so a
permanently-stuck endpoint cannot hold queued audio in limbo forever), and it
stops on the SAME interrupt flag :meth:`on_speech_started` sets, immediately —
whatever is still in the pacing buffer at that instant (or, symmetrically,
whatever :meth:`speak` queued a moment too late to make it into the buffer at
all) is never fed and is counted, exactly, on :attr:`Voice.queued_not_traced`
— a sample count, visible on both :class:`SpeakResult` (a snapshot at the
moment ``speak()`` returns) and :meth:`Voice.status` (live, since pacing and a
barge-in both continue/can happen after ``speak()`` has already returned).

The pacing thread is a resource like any other this package hands out
(lesson 6, shutdown is a feature): :meth:`Voice.close` stops it with a
bounded join and reports what it left unfinished, via
:class:`VoiceCloseReport` — the daemon (task ``t15``) is expected to call it
on its own shutdown path, the same way it will call
:meth:`~embodiment.audio.endpoint.AudioEndpoint.close`.

Round 4, defect 4 (the pacing bound):

4. **``voice-pace-stalled`` fired on healthy runs.** A live daemon session
   measured 9 false stalls in 30 turns (3 in 6). Diagnosed against ``t7``'s
   real ``HostEndpoint`` semantics on this branch: ``playing`` correctly
   reads ``False`` the instant the writer finishes sounding one sentence and
   stays that way until the NEXT ``play()`` call — which can legitimately be
   several seconds away if that sentence's own synthesis call is slow. The
   old fixed :data:`PACE_STALL_TICKS` (2 s) was shorter than a normal
   inter-sentence gap. Fixed by widening the tolerance to "one sentence
   gap" (the coordinator's first option): :meth:`Voice._pace_stall_limit_ticks`
   derives the bound from ``config.speech_deadline`` — the same budget one
   TTS call is already allowed — with :data:`PACE_STALL_TICKS` kept only as
   a floor for an unusually small ``speech_deadline``. A permanently broken
   endpoint (never plays, ever) is still caught, just after a more honest
   wait. Test: an endpoint whose ``playing`` flickers false between
   sentences within that budget → zero stalls recorded.

"""

from __future__ import annotations

import threading

from embodiment import safe_reason
from embodiment.voice.vocab import (
    BYTES_PER_SAMPLE,
    MAX_FEATURE_FRAMES,
    PACE_SLICE_BYTES,
    PACE_SLICE_S,
    PACE_STALL_TICKS,
    VOICE_ENDPOINT_FAILED,
    VOICE_PACE_STALLED,
)


class _VoicePace:
    """The pacing thread and feature feeding (mixin of :class:`Voice`)."""

    # ── internals: pacing (round 2) ─────────────────────────────────────

    def _enqueue_pace(self, pcm: bytes) -> None:
        """Queue *pcm* (already handed to ``play()``) for real-time tracing.

        If a barge-in raced this call — the interrupt flag was set between
        ``play()`` succeeding and this running — the bytes are counted as
        untraced directly rather than appended to a buffer nothing will ever
        drain again (the barge-in's own drain already ran, or is about to,
        and won't see this late arrival).
        """
        with self._pace_cv:
            if self._interrupted.is_set() or self._pace_stop.is_set():
                with self._state_lock:
                    self.queued_not_traced += len(pcm) // BYTES_PER_SAMPLE
                return
            self._pace_buffer.extend(pcm)
            self._pace_cv.notify_all()
        self._ensure_pace_thread()

    def _drop_pace_buffer(self) -> int:
        """Clear the pacing buffer NOW, counting whatever was in it. Idempotent."""
        with self._pace_cv:
            dropped_bytes = len(self._pace_buffer)
            if dropped_bytes:
                self._pace_buffer.clear()
            self._pace_cv.notify_all()
        if dropped_bytes:
            with self._state_lock:
                self.queued_not_traced += dropped_bytes // BYTES_PER_SAMPLE
        return dropped_bytes

    def _ensure_pace_thread(self) -> None:
        with self._pace_cv:
            if self._pace_thread is not None and self._pace_thread.is_alive():
                return
            if self._pace_stop.is_set():
                return
            self._pace_thread = threading.Thread(
                target=self._pace_worker, name="embodiment-voice-pace", daemon=True
            )
            self._pace_thread.start()

    def _pace_worker(self) -> None:
        """Drains the pacing buffer :data:`PACE_SLICE_BYTES` at a time, at
        :data:`PACE_SLICE_S` real-time cadence, off the caller's thread.

        Runs for the lifetime of this :class:`Voice` (lazily started, stopped
        only by :meth:`close`) rather than once per :meth:`speak` call, so a
        reply queued while the previous one is still draining keeps being
        paced by the SAME thread and timeline.
        """
        while True:
            with self._pace_cv:
                while not self._pace_buffer and not self._pace_stop.is_set():
                    self._pace_cv.wait(timeout=0.5)
                if self._pace_stop.is_set() and not self._pace_buffer:
                    return
            self._pace_tick()

    def _pace_stall_limit_ticks(self) -> int:
        """How many consecutive not-playing ticks the pacing buffer tolerates
        before its remainder is dropped as :data:`VOICE_PACE_STALLED`.

        Round 4: derived from what it bounds (lesson 1) — a genuine, harmless
        gap between two sentences is bounded by how long ONE sentence's
        synthesis call may legitimately take (``config.speech_deadline``),
        since a real ``HostEndpoint`` correctly reports ``playing=False`` the
        instant it finishes sounding the previous sentence and stays that
        way until ``play()`` is called again for the next one. The old fixed
        2 s bound under-estimated this and fired spuriously on a live,
        healthy daemon session — see the module docstring's "Round 4"
        section. :data:`PACE_STALL_TICKS` remains a FLOOR, for a config with
        an unusually small ``speech_deadline``.
        """
        derived = int(self._config.speech_deadline / PACE_SLICE_S)
        return max(PACE_STALL_TICKS, derived)

    def _pace_tick(self) -> None:
        """One paced feed step. See the module docstring's pacing section."""
        if self._interrupted.is_set() or self._pace_stop.is_set():
            self._drop_pace_buffer()
            self._pace_stall_ticks = 0
            return

        if not self._endpoint_playing_safe():
            self._pace_stall_ticks += 1
            if self._pace_stall_ticks > self._pace_stall_limit_ticks():
                dropped = self._drop_pace_buffer()
                if dropped:
                    self._degrade(
                        VOICE_PACE_STALLED,
                        f"dropped {dropped} bytes: endpoint never reported playing",
                    )
                self._pace_stall_ticks = 0
            self._interrupted.wait(timeout=PACE_SLICE_S)
            return
        self._pace_stall_ticks = 0

        with self._pace_cv:
            if not self._pace_buffer:
                return
            chunk = bytes(self._pace_buffer[:PACE_SLICE_BYTES])
            del self._pace_buffer[:PACE_SLICE_BYTES]
        self._feed_features(chunk)
        self._interrupted.wait(timeout=PACE_SLICE_S)

    def _endpoint_playing_safe(self) -> bool:
        try:
            return bool(self._current_endpoint().playing)
        except Exception as exc:  # noqa: BLE001  # endpoint promised never to raise; degrade anyway
            self._degrade(VOICE_ENDPOINT_FAILED, safe_reason.describe_exception(exc))
            return False

    # ── internals ────────────────────────────────────────────────────────

    def _feed_features(self, pcm: bytes) -> None:
        try:
            frames = self._features.feed(pcm)
        except Exception as exc:  # noqa: BLE001  # a dashboard trace glitch must not stop speech
            self._degrade(VOICE_ENDPOINT_FAILED, safe_reason.describe_exception(exc))
            return
        with self._state_lock:
            for frame in frames:
                if len(self.feature_frames) >= MAX_FEATURE_FRAMES:
                    self.feature_frames_dropped += 1
                    continue
                self.feature_frames.append(frame)
