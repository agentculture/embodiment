"""embodiment.daemon.app.dx.ears — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The ear registry: exactly one. Split out of :mod:`embodiment.daemon.app` to keep each file
under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment.audio.endpoint import SAMPLE_RATE_HZ as PLAYBACK_RATE_HZ
from embodiment.audio.endpoint import NullEndpoint
from embodiment.daemon.app.codes import (
    APP_CAPTURE_FAILED,
    APP_CLOSED,
    APP_EAR_ATTACH_FAILED,
    APP_EAR_DETACH_FAILED,
    APP_EAR_PREEMPTED,
    APP_EAR_REFUSED,
    APP_EAR_TEARDOWN_TIMEOUT,
    ENDPOINT_PLAYBACK_QUIET,
    TEARDOWN_DEADLINE_S,
    WARMUP_SILENCE_S,
    _describe,
    _safe_name,
)
from embodiment.daemon.app.config import EarHandover
from embodiment.daemon.app.status import _probe


class _EarsMixin:
    """DaemonApp: the ear registry: exactly one."""

    # ── the ear registry: exactly one ────────────────────────────────────

    def attach_ear(self, name: object, endpoint: Any) -> EarHandover:
        """Make *endpoint* the one active ear. Never raises.

        A second attach pre-empts or is refused by policy; either way exactly
        one ``state`` event and one ledger record describe the handover.
        """
        ear = _safe_name(name)
        with self._ear_lock:
            if self._closed:
                self._record(APP_CLOSED, f"attach_ear after close: {ear}")
                return EarHandover(ear=ear, attached=False, refused=True, reason="closed")
            previous = self._ear_name
            if previous is not None and not self._config.preempt_ear:
                self._refusals += 1
                self._publish(
                    "state",
                    {
                        "component": "ear",
                        "status": "refused",
                        "ear": ear,
                        "previous": previous,
                    },
                )
                self._record(APP_EAR_REFUSED, f"{ear} refused; {previous} keeps the session")
                return EarHandover(
                    ear=ear,
                    attached=False,
                    refused=True,
                    previous=previous,
                    reason="one ear at a time",
                )
            if previous is not None:
                self._teardown_ear()
            if not self._install_ear(ear, endpoint):
                return EarHandover(
                    ear=ear, attached=False, previous=previous, reason="attach failed"
                )
            if previous is not None:
                self._handovers += 1
                self._publish(
                    "state",
                    {
                        "component": "ear",
                        "status": "handover",
                        "ear": ear,
                        "previous": previous,
                    },
                )
                self._record(APP_EAR_PREEMPTED, f"{previous} displaced by {ear}")
            else:
                self._publish(
                    "state",
                    {"component": "ear", "status": "attached", "ear": ear, "previous": None},
                )
            self._log("ear-attached", ear=ear, previous=previous)
            self._publish_mic()
            return EarHandover(
                ear=ear, attached=True, preempted=previous is not None, previous=previous
            )

    def detach_ear(self, *, publish: bool = True, deadline: Optional[float] = None) -> EarHandover:
        """Drop the active ear, whichever it is. Idempotent; never raises."""
        with self._ear_lock:
            previous = self._ear_name
            if previous is None:
                return EarHandover(ear="", attached=False, previous=None, reason="no ear")
            self._teardown_ear(deadline)
            if publish:
                self._publish(
                    "state",
                    {
                        "component": "ear",
                        "status": "detached",
                        "ear": previous,
                        "previous": previous,
                    },
                )
                self._publish_mic()
            self._log("ear-detached", ear=previous)
            return EarHandover(ear="", attached=False, previous=previous)

    def _install_ear(self, ear: str, endpoint: Any) -> bool:
        """Attach, dial, capture, speak. In that order. Returns whether it took.

        The order is the fix for a live defect, not a preference. Capture used
        to start before the realtime session was dialled, and an endpoint's
        capture thread is live the moment ``start_capture`` returns — so on
        the restart of 2026-09-22 the first three frames found
        ``self._ears is None`` and were recorded as ``app-capture-failed``
        carrying an ``AttributeError`` (``'NoneType' object has no attribute
        'send_audio'``: 47 characters, fingerprint ``636e0031``, exactly what
        the ledger showed). Dialling first costs nothing — the session's rate
        comes from a property the endpoint answers without capturing — and it
        means a frame always has somewhere to go.
        """
        generation = self._generation + 1
        if not self._safely(endpoint.attach, APP_EAR_ATTACH_FAILED, ear):
            self._safely(endpoint.detach, APP_EAR_DETACH_FAILED, ear)
            return False
        self._generation = generation
        self._ear_name = ear
        self._ear_endpoint = endpoint
        self._features_in.reset()
        self._ensure_ears_session(ear, endpoint)
        try:
            endpoint.start_capture(self._frame_callback(generation))
        except Exception as exc:  # noqa: BLE001  # an endpoint is not trusted to keep its word
            self._record(APP_EAR_ATTACH_FAILED, f"{ear}: {_describe(exc)}")
            self._ear_name = None
            self._ear_endpoint = None
            self._generation += 1
            self._safely(endpoint.detach, APP_EAR_DETACH_FAILED, ear)
            return False
        self._ensure_voice(ear, endpoint)
        self._safely(self._fillers_attached, APP_EAR_ATTACH_FAILED, f"{ear} fillers")
        self._carry_mute(ear, endpoint)
        self._warm_up_playback(endpoint)
        self._fold_endpoint(endpoint)
        return True

    def _carry_mute(self, ear: str, endpoint: Any) -> None:
        """Apply the operator's last mute decision to a newly attached ear.

        Found answering the review's Q6: without this, a handover silently
        un-mutes. The mic is muted by muting the ENDPOINT, and a new endpoint
        starts at its own default (hot) — so an operator who muted, then had
        a browser ear pre-empt the host one (or used stop/start, which builds
        a fresh endpoint), got a live microphone back without asking for it.
        The ``mic`` event did report the change, so it was visible rather than
        secret, but visible is not the same as intended.

        "Hot mic on start" (``CLAUDE.md``) is about the daemon's INITIAL
        state, which is what :attr:`_mute_intent` defaults to. After that the
        operator's last word travels with the ear.
        """
        if not self._mute_intent:
            return
        self._safely(lambda: endpoint.mute(True), APP_CAPTURE_FAILED, f"{ear} mute")

    def _ensure_voice(self, ear: str, endpoint: Any) -> None:
        """ONE :class:`~embodiment.voice.Voice` for the daemon's life, re-pointed.

        Built by the injected factory the first time an ear attaches, and
        afterwards handed the new endpoint with ``set_endpoint`` (t12 round 3)
        rather than rebuilt. Three reasons, all of them defects in the
        rebuild-per-ear shape this replaces:

        * a new :class:`Voice` starts its degradation list empty while this
          app's fold index still pointed past it, so the new voice's first
          degradations were silently skipped until its count caught up;
        * every rebuild started a new pacing thread and a new timeline, which
          is exactly what that module's pacing worker is written to avoid; and
        * ``queued_not_traced`` and the degradation counts — the numbers that
          say what a handover cost — were thrown away with the old object.
        """
        voice = self._voice
        if voice is None:
            try:
                self._voice = self._voice_factory(endpoint)
            except Exception as exc:  # noqa: BLE001  # a factory is a seam, not a promise
                self._voice = None
                self._record(APP_EAR_ATTACH_FAILED, f"{ear} voice: {_describe(exc)}")
            return
        self._safely(lambda: voice.set_endpoint(endpoint), APP_EAR_ATTACH_FAILED, f"{ear} voice")

    def _warm_up_playback(self, endpoint: Any) -> None:
        """Play a short silence so the playback link is checked before Gwen speaks.

        The endpoint only verifies that its player landed on the intended node
        once a player actually exists, so before this an ear that had never
        spoken reported ``playback_target_verified: None`` — indistinguishable,
        to anything asserting on it, from an endpoint that does not verify at
        all. A tenth of a second of zeros starts the player, the check runs,
        and the verdict is a real boolean before the first reply.

        NOT a fault path: a warm-up that fails is counted
        (``status()["ear"]["warmup_failures"]``) and nothing is written to the
        ledger — the ledger records what went wrong, and a warm-up is a
        convenience, not a promise. It is also not a turn: nothing is
        published, no reply exists, and the voice is not involved.

        Asynchronous by design: the verdict lands when the endpoint's own
        thread has started the child and inspected the link, typically inside
        a second. This does not wait for it — an attach on the hot path must
        not block on an audio server — so a caller asserting on the boolean
        should poll it with a bound rather than read it the instant attach
        returns.
        """
        silence = b"\x00\x00" * int(PLAYBACK_RATE_HZ * WARMUP_SILENCE_S)
        try:
            endpoint.play(silence)
        except Exception:  # noqa: BLE001  # a warm-up is a convenience, never a promise
            with self._lock:
                self._warmup_failures += 1
            return
        with self._lock:
            self._warmups += 1

    def _fold_endpoint(self, endpoint: Any) -> None:
        """Record what the endpoint says about ITSELF at the moment it attaches.

        An endpoint that cannot import its driver, cannot find a device, or
        cannot open a stream still *attaches* — it degrades rather than
        raising, exactly as this package requires. Without this, ``status()``
        would show an ear called ``host`` with nothing behind it and the
        ledger would say nothing (``CLAUDE.md``: a healthy-looking ``status``
        is not evidence that Gwen heard anything).
        """
        probed = _probe(endpoint) or {}
        for key in ("degradation", "degradation_in", "degradation_out"):
            record = probed.get(key)
            if isinstance(record, dict) and record.get("code"):
                self._record(record.get("code", ""), record.get("reason", ""), source="endpoint")
        quiet = probed.get("playback_quiet_count")
        if isinstance(quiet, int) and not isinstance(quiet, bool) and quiet > 0:
            # Round 8 reports a quiet sink as a COUNTER and an event of its
            # own, not on one of the three degradation slots above, so it
            # would otherwise never reach the ledger — and a reply nobody can
            # hear is exactly the failure a host needs named rather than
            # inferred from silence.
            self._record(
                ENDPOINT_PLAYBACK_QUIET,
                f"the sink is below the floor or system-muted ({quiet}x)",
                source="endpoint",
            )

    def _teardown_ear(self, deadline: Optional[float] = None) -> None:
        """Stop the current ear, within a bound. Every failure recorded, none raised.

        Bounded because it is not only reached from :meth:`close`: a handover
        runs it on the attaching thread, holding the ear lock, and an endpoint
        whose ``stop_capture`` blocks would hold that lock for as long as the
        device felt like it. The operator asked for a different ear; waiting
        for a dead one serves nobody.

        What the bookkeeping does FIRST is what makes giving up safe: the
        generation is bumped and ``_ear_name``/``_ear_endpoint`` cleared
        before any endpoint call, so a hung endpoint's late frames are already
        stale, ``status()`` never touches it, and nothing routes to it again.
        An endpoint that overruns is recorded
        (:data:`APP_EAR_TEARDOWN_TIMEOUT`) and kept on the unreaped list for a
        later :meth:`close` to retry — the same shape t7's endpoint uses for a
        child it could not reap.
        """
        endpoint, ear = self._ear_endpoint, self._ear_name or ""
        self._ear_name = None
        self._ear_endpoint = None
        self._generation += 1
        voice = self._voice
        if voice is not None:
            self._fold_voice(voice)

        def work() -> None:
            # No verdict of its own: every sub-call below is folded through
            # _safely, which records the failure and moves on. The only way
            # this step reads as failure is _bounded's timeout, which the
            # caller counts and records below.
            if voice is not None:
                # The voice outlives the ear: it is pointed at a NullEndpoint
                # rather than closed, so a reply with no ear attached is still
                # PUBLISHED through the one code path that publishes replies,
                # and the next attach costs a re-point instead of a rebuild.
                # Inside the bound because re-pointing stops the OLD endpoint,
                # which is exactly the call that can hang.
                self._safely(
                    lambda: voice.set_endpoint(NullEndpoint()),
                    APP_EAR_DETACH_FAILED,
                    f"{ear} voice",
                )
            if endpoint is None:
                return
            self._safely(endpoint.stop_capture, APP_EAR_DETACH_FAILED, ear)
            self._safely(endpoint.detach, APP_EAR_DETACH_FAILED, ear)
            self._safely(lambda: endpoint.close(TEARDOWN_DEADLINE_S), APP_EAR_DETACH_FAILED, ear)

        bound = TEARDOWN_DEADLINE_S if deadline is None else max(0.05, float(deadline))
        if self._bounded(work, bound):
            return
        with self._lock:
            self._teardown_timeouts += 1
            if endpoint is not None:
                self._unreaped_endpoints.append(endpoint)
        self._record(
            APP_EAR_TEARDOWN_TIMEOUT,
            f"{_safe_name(ear)} did not stop inside {bound}s; kept for a later close",
        )
