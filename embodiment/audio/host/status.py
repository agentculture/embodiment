"""The host endpoint's mute, events, sample rate and status.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

No voice, never a raise
------------------------
- :data:`DEGRADED_NO_BACKEND` — neither ``pw-record``/``pw-play`` nor
  ``arecord``/``aplay`` are on ``PATH`` (checked once, at construction, via
  ``shutil.which`` — never a subprocess spawn just to probe for one).
- :data:`DEGRADED_DEVICE_UNRESOLVED` — no explicit device was configured and
  auto-detecting the reSpeaker by name (``/proc/asound/cards``, matching
  ``"XVF3800"``) found more than one candidate. Zero candidates is NOT a
  fault — it falls back to the ALSA/pipewire default device, the same as no
  device being named at all. The candidate COUNT is recorded, never a raw
  device name (config content is not reason-field content, the same
  discipline round 3b applied to a name-substring match).
- :data:`DEGRADED_OPEN` — the capture or playback subprocess could not even
  be started (``OSError`` from ``Popen`` — usually the binary vanishing
  between the ``which`` check and the spawn). Tracked PER DIRECTION
  (round 2 finding 6b's lesson: one direction's fault must never block the
  other), with the SAME cooldown-before-retry discipline round 3 finding 1
  built for a dead output device — a live TTS reply calls
  :meth:`~HostEndpoint.play` roughly every 20 ms, and retrying a `Popen`
  that keeps failing on every single call would be exactly the "200
  attempts across 100 calls" defect round 3 fixed, just with a process spawn
  in place of a PortAudio open.
- :data:`DEGRADED_WRITE_FAILED` — the playback subprocess died mid-reply
  (``BrokenPipeError``/``OSError`` writing to its stdin — round 3 finding 2,
  recurring at a pipe instead of a PortAudio stream). Same fix: close, drop,
  cooldown, never a silent ``callback_errors`` bump.
- :data:`DEGRADED_CAPTURE_ENDED` — the capture subprocess exited (EOF on its
  stdout) without :meth:`~HostEndpoint.stop_capture` asking it to.
- :data:`DEGRADED_DEVICE_MISMATCH` — round 7 (BLOCKER): a started stream
  verifiably linked to a DIFFERENT pipewire node than the one this module
  resolved and asked for. See the round 7 section below.
- :data:`DEGRADED_PIPEWIRE_UNAVAILABLE` — round 7: ``pw-dump`` is missing or
  unparsable, so no pipewire target could be verified.
- :data:`DEGRADED_PLAYBACK_QUIET` — round 8: the resolved pipewire sink is
  below :data:`PLAYBACK_VOLUME_FLOOR` or system-muted, read via ``wpctl``,
  never changed by this module. See the round 8 section above.

All eight never raise. The first two, and any pipewire target-resolution
fault (round 7) or volume read (round 8), are checked once, at construction.

"""

from __future__ import annotations

from embodiment.audio.host.common import CAPTURE_RATE_HZ, PLAYER_LATENCY_MS


class _HostStatus:
    """Mute, events, sample rate and status (mixin of :class:`HostEndpoint`)."""

    # -- mute --------------------------------------------------------------

    def mute(self, muted: bool) -> None:
        """Round 7b finding 1: the check, the set, and the event are ONE
        critical section under ``_counter_lock`` (an ``RLock``, so nesting
        into ``_record_event`` below is safe) — otherwise two concurrent
        callers reading the same ``self._muted`` before either writes it
        could both decide "this is a change" and each record an event for
        what is, logically, ONE transition. Not reproduced under load (3000
        calls through a barrier, 0 duplicates — the window is a few
        bytecodes under the GIL) but the guarantee should not rest on that.
        """
        muted = bool(muted)
        with self._counter_lock:
            if muted == self._muted:
                return
            self._muted = muted
            self._record_event({"type": "mute", "muted": muted})

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def events(self) -> tuple[dict[str, object], ...]:
        """The retained (bounded) event log, in order. Never carries audio content."""
        with self._counter_lock:
            return tuple(self._events)

    @property
    def sample_rate(self) -> int:
        """The rate (Hz) of frames delivered to ``on_frame`` — :data:`CAPTURE_RATE_HZ`.

        Decision 15 (operator, issue #85): the ears send the device's
        NATIVE 16 kHz; a caller (the daemon) reads this and passes it to the
        realtime session as ``input_sample_rate`` instead of assuming
        :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ` (24 kHz). See the
        module docstring.
        """
        return CAPTURE_RATE_HZ

    # -- introspection -----------------------------------------------------

    def status(self) -> dict[str, object]:
        with self._counter_lock:
            counters = {
                "capture_muted_dropped": self._capture_muted_dropped,
                "callback_errors": self._callback_errors,
                "mute_event_count": self._mute_event_count,
                "events_retained": len(self._events),
                "playback_overflow_count": self._playback_overflow_count,
                "playback_written_samples": self._playback_written_samples,
                "playback_total_pushed_samples": self._playback_total_pushed_samples,
                "playback_stop_discarded_total": self._playback_stop_discarded_total,
                "playback_stale_write_count": self._playback_stale_write_count,
                "playback_queued_bytes": self._playback_queued_bytes,
                "playback_dropped_no_device": self._playback_dropped_no_device,
                "output_degrade_attempts": self._output_degrade_attempts,
                "playback_target_mismatch_count": self._playback_target_mismatch_count,
                "capture_target_mismatch_count": self._capture_target_mismatch_count,
                "playback_target_ambiguous_count": self._playback_target_ambiguous_count,
                "capture_target_ambiguous_count": self._capture_target_ambiguous_count,
                "playback_volume_unparsable_count": self._playback_volume_unparsable_count,
                "playback_quiet_count": self._playback_quiet_count,
            }
        return {
            "attached": self._attached,
            "capturing": self._capturing,
            "playing": self._playing,
            "muted": self._muted,
            "closed": self._closed,
            "backend": self._backend,
            "device": self._device,
            "degradation": self._degradation.to_dict() if self._degradation else None,
            "degradation_in": self._degradation_in.to_dict() if self._degradation_in else None,
            "degradation_out": self._degradation_out.to_dict() if self._degradation_out else None,
            "playback_target_verified": self._playback_target_verified,
            "capture_target_verified": self._capture_target_verified,
            "playback_volume": self._playback_volume,
            "playback_muted_by_system": self._playback_muted_by_system,
            "playback_latency_ms": PLAYER_LATENCY_MS,
            "close_report": self._last_close_report.to_dict() if self._last_close_report else None,
            **counters,
        }
