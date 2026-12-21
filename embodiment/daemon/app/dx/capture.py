"""embodiment.daemon.app.dx.capture — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The ear's endpoints, capture, clients and the mic. Split out of :mod:`embodiment.daemon.app` to
keep each file under 400 lines: the methods moved here unchanged and reach the rest of the app
through ``self``.
"""

from __future__ import annotations

from typing import Any, Callable

from embodiment.audio.endpoint import NullEndpoint
from embodiment.daemon.app.codes import (
    _STALE_FRAME_TOLERANCE,
    APP_CAPTURE_FAILED,
    APP_EAR_DETACH_FAILED,
    APP_FEATURES_FAILED,
    APP_FRAME_FROM_STALE_EAR,
    APP_FRAMES_NO_SESSION,
    APP_FRAMES_REFUSED,
    APP_NO_ENDPOINT,
    MAX_FEATURE_DRAIN,
    _describe,
    _safe_name,
)


class _CaptureMixin:
    """DaemonApp: the ear's endpoints, capture, clients and the mic."""

    def _reap_endpoints(self, deadline: float) -> bool:
        """Retry the endpoints a handover had to give up on. Never raises."""
        with self._lock:
            pending, self._unreaped_endpoints = self._unreaped_endpoints, []
        if not pending:
            return True
        share = max(0.05, float(deadline) / len(pending))
        reaped = True
        for endpoint in pending:

            def close_one(ep: Any = endpoint) -> None:
                # No verdict: whether the close RAISED is recorded by _safely,
                # and is a different fact from whether it RETURNED. Only the
                # second one is what this bound is asking about.
                self._safely(lambda: ep.close(share), APP_EAR_DETACH_FAILED, "unreaped")

            if not self._bounded(close_one, share):
                reaped = False
                with self._lock:
                    self._unreaped_endpoints.append(endpoint)
        return reaped

    def _safely(self, call: Callable[[], Any], code: str, what: str) -> bool:
        """Run *call*, recording any failure under *code*. Never raises."""
        try:
            call()
        except Exception as exc:  # noqa: BLE001  # every teardown step is best-effort
            self._record(code, f"{_safe_name(what)}: {_describe(exc)}")
            return False
        return True

    def _attach_default_ear(self) -> None:
        """The host ear — degraded if there is no device — or a recorded stand-in.

        Which one a host should expect, stated because the two look similar in
        the ledger and are not the same fact:

        * **No driver, no device, or a stream that will not open** (no
          ``sounddevice`` on this box, no PortAudio, no microphone): the
          factory still returns a :class:`~embodiment.audio.host.HostEndpoint`
          and ``attach()`` degrades rather than raising. The ear is
          ``host``, ``status()["ear"]["degraded"]`` is ``True``, and the
          endpoint's own code (``audio-host-import-failed``,
          ``audio-host-portaudio-missing``, ``audio-host-no-devices``,
          ``audio-host-open-failed``) is in the ledger. This is deliberate: a
          host ear that is present-but-deaf can be *recovered* without
          restarting the daemon — install the driver or plug the device in,
          then ``POST /api/voice/stop`` and ``/api/voice/start``, which builds
          a fresh endpoint. A :class:`NullEndpoint` could not recover, because
          nothing would ever build a real one again.
        * **The factory itself failed or was never given** (it raised, or
          returned ``None``): there is nothing to recover, so a
          :class:`NullEndpoint` stands in under the ear name ``null`` with
          :data:`APP_NO_ENDPOINT` recorded. The daemon still hears nothing and
          still speaks into the void, which is the same behaviour by a
          different route — hence one code path, not two.

        Either way ``status()["ear"]`` names which (``kind``) and says it is
        degraded, because "a healthy-looking ``status`` is not evidence that
        Gwen heard anything" (``CLAUDE.md``).
        """
        endpoint: Any = None
        if self._endpoint_factory is not None:
            try:
                endpoint = self._endpoint_factory()
            except Exception as exc:  # noqa: BLE001  # no device is a degradation, not a crash
                self._record(APP_NO_ENDPOINT, _describe(exc))
                endpoint = None
        if endpoint is None:
            if self._endpoint_factory is not None:
                pass  # the failure above is already recorded
            self._record(APP_NO_ENDPOINT, "no audio endpoint; the daemon speaks into the void")
            endpoint = NullEndpoint()
            self.attach_ear("null", endpoint)
            return
        self.attach_ear("host", endpoint)

    def _frame_callback(self, generation: int) -> Callable[[bytes], None]:
        """A capture callback bound to ONE ear generation. Never raises at the device."""

        def on_frame(pcm: bytes) -> None:
            if generation != self._generation:
                self._note_stale_frame(generation)
                return
            with self._lock:
                self._frames_captured += 1
            ears = self._ears
            if ears is None:
                # No session to send to — a factory that failed, or an ear
                # attached before one could be dialled. Named and counted
                # rather than left to raise an AttributeError that reads like
                # a bug in the transport.
                with self._lock:
                    self._frames_dropped_no_session += 1
                self._record(APP_FRAMES_NO_SESSION, "no realtime session to send to", once=True)
                return
            try:
                accepted = ears.send_audio(pcm)
            except Exception as exc:  # noqa: BLE001  # the ears client is a seam
                self._record(APP_CAPTURE_FAILED, _describe(exc), once=True)
            else:
                # The client's own answer: False is a frame that went nowhere,
                # and it is counted as such, not as forwarded.
                if accepted is False:
                    with self._lock:
                        self._frames_refused += 1
                    self._record(
                        APP_FRAMES_REFUSED,
                        "the realtime client refused a frame (no session, or its queue is full)",
                        once=True,
                    )
                else:
                    with self._lock:
                        self._frames_forwarded += 1
                    # Only what the server got: the tap's offsets are its clock (d11).
                    self._tap.feed(pcm)
            self._publish_features("in", self._features_in, pcm)

        return on_frame

    def _note_stale_frame(self, generation: int) -> None:
        """A frame from an ear that is no longer the ear. Count it; judge it. Never raises.

        One late frame is not a fault — it is what a handover looks like from
        inside the displaced endpoint's capture thread, and it showed up in
        the ledger on the first live stop for exactly that reason. So the
        first frame of a retired generation is counted and published as a
        ``state`` event, and only a count that keeps GROWING past
        :data:`_STALE_FRAME_TOLERANCE` is recorded: that is an ear that will
        not stop, which is the fault worth waking someone for.

        The per-generation count is kept for ONE generation at a time — the
        one currently delivering late frames — so a daemon that hands over all
        day accumulates nothing.
        """
        with self._lock:
            self._stale_frames += 1
            if generation != self._stale_generation:
                self._stale_generation = generation
                self._stale_generation_frames = 0
                self._stale_generation_recorded = False
            self._stale_generation_frames += 1
            count = self._stale_generation_frames
            total = self._stale_frames
            first = count == 1
            crossing = count > _STALE_FRAME_TOLERANCE and not self._stale_generation_recorded
            if crossing:
                self._stale_generation_recorded = True
        if first or crossing:
            self._publish(
                "state",
                {
                    "component": "ear",
                    "status": "stale-frame",
                    "stale_frames": total,
                    "generation": generation,
                },
            )
        if crossing:
            self._record(
                APP_FRAME_FROM_STALE_EAR,
                f"a retired ear has delivered {count} frames since the handover",
            )

    def _publish_features(self, direction: str, extractor: Any, pcm: bytes) -> None:
        try:
            frames = extractor.feed(pcm)
        except Exception as exc:  # noqa: BLE001  # a dashboard trace must not stop the ear
            self._record(APP_FEATURES_FAILED, f"{direction}: {_describe(exc)}", once=True)
            return
        for frame in frames:
            self._publish("features", {"direction": direction, **frame})

    def _drain_out_features(self) -> None:
        """Publish what the voice traced from PLAYED audio since the last pump.

        Through :meth:`~embodiment.voice.Voice.drain_features` only (t12 round
        3), never by slicing ``feature_frames`` from outside: that list is
        appended to under the voice's own lock by its pacing thread, and a
        caller reaching past that lock is a race waiting for a slow pump.
        """
        voice = self._voice
        if voice is None:
            return
        try:
            taken = voice.drain_features(MAX_FEATURE_DRAIN)
        except Exception as exc:  # noqa: BLE001  # the voice is a seam like any other
            self._record(APP_FEATURES_FAILED, f"out: {_describe(exc)}", once=True)
            return
        for frame in taken or ():
            if isinstance(frame, dict):
                self._publish("features", {"direction": "out", **frame})

    # ── clients: published, never read by the turn ───────────────────────

    def attach_client(self, *, remote: bool = False) -> int:
        """One more viewer or browser ear. Information only."""
        with self._lock:
            self._clients += 1
            if remote:
                self._remote_clients += 1
            counts = (self._clients, self._remote_clients)
        self._publish("clients", {"count": counts[0], "remote": counts[1]})
        return counts[0]

    def detach_client(self, *, remote: bool = False) -> int:
        """One fewer viewer. Never negative; information only."""
        with self._lock:
            self._clients = max(0, self._clients - 1)
            if remote:
                self._remote_clients = max(0, self._remote_clients - 1)
            counts = (self._clients, self._remote_clients)
        self._publish("clients", {"count": counts[0], "remote": counts[1]})
        return counts[0]

    # ── the mic ──────────────────────────────────────────────────────────

    def set_mute(self, muted: bool) -> dict[str, Any]:
        """Mute or unmute the capture path (the endpoint enforces it before encode)."""
        endpoint = self._ear_endpoint
        wanted = bool(muted)
        if endpoint is None:
            # Remembered anyway: the next ear to attach honours it rather than
            # coming up hot because nothing was listening when it was asked.
            with self._lock:
                self._mute_intent = wanted
            self._record(APP_NO_ENDPOINT, "mute requested with no ear attached")
            return {"muted": wanted, "ear": self._ear_name, "applied": False}
        with self._lock:
            self._mute_intent = wanted
        applied = self._safely(lambda: endpoint.mute(wanted), APP_CAPTURE_FAILED, "mute")
        self._publish_mic()
        return {"muted": self._muted(), "ear": self._ear_name, "applied": applied}

    def _muted(self) -> bool:
        endpoint = self._ear_endpoint
        if endpoint is None:
            return True
        try:
            return bool(endpoint.muted)
        except Exception as exc:  # noqa: BLE001  # an endpoint probe is not trusted
            self._record(APP_CAPTURE_FAILED, f"muted: {_describe(exc)}")
            return True

    def _publish_mic(self) -> None:
        ear = self._ear_name
        self._publish("mic", {"hot": ear is not None and not self._muted(), "ear": ear})
