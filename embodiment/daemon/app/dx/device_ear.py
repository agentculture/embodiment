"""embodiment.daemon.app.dx.device_ear — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The device ear (owner decision d8): the page's own microphone and speaker as Gwen's one ear,
relayed through the dashboard's ``GET /api/ear``. Off unless ``EMBODIMENT_DEVICE_VOICE=on``
(:mod:`embodiment.daemon.device_voice`); off, :meth:`_device_ear_control` is never bound.

One lease at a time. Opening one builds a :class:`~embodiment.audio.remote.RemoteEndpoint`
on loopback (port picked by the system, a fresh secret from :mod:`secrets`) and attaches it
through :meth:`attach_ear`, so the handover and pre-empt policy, the mute carried over and
the voice re-pointed are the ones every ear gets: Gwen's replies, the arrival tone and the
warm-up all go through the active endpoint's ``play``, which is this one while it is
attached. Releasing the lease detaches the ear only if its endpoint is still the active one.
"""

from __future__ import annotations

import secrets
from typing import Any

from embodiment.audio.remote import RemoteEndpoint
from embodiment.daemon import device_voice as device_voice_module
from embodiment.daemon.app.codes import APP_EAR_DETACH_FAILED

#: Bytes of randomness in the endpoint's per-connection secret.
DEVICE_EAR_SECRET_BYTES = 32
#: Bound on closing an endpoint a later handover displaced (it is normally stopped already).
DEVICE_EAR_CLOSE_S = 0.5


def make_device_endpoint(secret: str) -> Any:
    """A :class:`RemoteEndpoint` on loopback, any free port. A seam the tests patch."""
    return RemoteEndpoint(secret=secret, host="127.0.0.1", port=0)


class _DeviceEarMixin:
    """DaemonApp: the device ear's lease, opened by the relay and released when it ends."""

    def _device_ear_control(self) -> dict[str, Any]:
        """Open the one lease: ``{"ok": True, "lease"}`` or ``{"ok": False, "code", ...}``.

        Never raises. Runs on the relay's own request thread (that connection is held for
        the session anyway), so a slow attach costs that connection, not the control pool.
        """
        state = self._device_ear
        # Reserved under the lock, so two upgrades at once cannot both pass the check while
        # the first is still attaching (the lock is not held across attach_ear).
        with state.lock:
            busy = state.lease is not None or state.reserved
            if not busy:
                state.reserved = True
        if busy:
            return state.refuse(device_voice_module.DEVICE_EAR_BUSY)
        try:
            outcome = self._open_device_ear()
        finally:
            with state.lock:
                state.reserved = False
        if isinstance(outcome, str):
            return state.refuse(outcome)
        return {"ok": True, "lease": outcome}

    def _open_device_ear(self) -> Any:
        """The lease, recorded; or the refusal code. Called only while the slot is reserved."""
        state = self._device_ear
        secret = secrets.token_urlsafe(DEVICE_EAR_SECRET_BYTES)
        try:
            endpoint = make_device_endpoint(secret)
        except Exception as exc:  # noqa: BLE001  # an endpoint that cannot be built is a refusal
            del exc
            return device_voice_module.DEVICE_EAR_UNAVAILABLE
        handover = self.attach_ear(device_voice_module.DEVICE_EAR_NAME, endpoint)
        if not handover.attached:
            return device_voice_module.DEVICE_EAR_REFUSED
        if not _listening(endpoint):
            # Attached but not serving (a bind failure degrades, it does not raise): give
            # the ear back rather than hold the session on an endpoint nobody can reach.
            self._release_endpoint(endpoint)
            return device_voice_module.DEVICE_EAR_UNAVAILABLE
        lease = device_voice_module.DeviceEarLease(endpoint, secret, self._device_ear_release)
        with state.lock:
            state.lease = lease
            state.opened += 1
        return lease

    def _device_ear_release(self, lease: device_voice_module.DeviceEarLease) -> None:
        """The relay ended: fold its counts in and detach the ear if it is still this one."""
        state = self._device_ear
        with state.lock:
            if state.lease is lease:
                state.lease = None
            state.released += 1
            state.frames_in += lease.frames_in
            state.frames_out += lease.frames_out
        self._release_endpoint(lease.endpoint)

    def _release_endpoint(self, endpoint: Any) -> None:
        with self._ear_lock:
            still_active = self._ear_endpoint is endpoint
            if still_active:
                self.detach_ear()
        if not still_active:
            # Displaced by a later handover, which already stopped it: closing again is
            # idempotent, and leaves no server thread behind if it was not.
            self._safely(
                lambda: endpoint.close(DEVICE_EAR_CLOSE_S),
                APP_EAR_DETACH_FAILED,
                device_voice_module.DEVICE_EAR_NAME,
            )

    def _device_voice_status(self) -> dict[str, Any]:
        return self._device_ear.status()


def _listening(endpoint: Any) -> bool:
    """Whether the endpoint is attached and serving a real port."""
    try:
        report = endpoint.status()
    except Exception as exc:  # noqa: BLE001  # an endpoint that cannot say is not serving
        del exc
        return False
    return bool(report.get("attached")) and int(getattr(endpoint, "bound_port", 0) or 0) > 0
