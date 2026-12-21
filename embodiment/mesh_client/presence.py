"""embodiment.mesh_client.presence — :class:`PresenceGauge`, a part of :mod:`embodiment.mesh_client`
(which re-exports it).

The wire, as agentirc answers it (read from ``agentirc/client.py`` and
``agentirc/protocol.py``, not guessed):

* **Presence** (culture ``protocol/extensions/presence.md``; agentirc
  ``skills/presence.py``; asked in embodiment#121). After ``001`` the client sets
  user mode ``+A`` — agentirc flips a row to ``offline`` on a TCP close only for a
  ``+A``/``+C`` client, so without it a crashed daemon stays listed in its last
  state — and publishes ``PRESENCE :{"state": ..., "since": ...}``, again on every
  state change. The state comes only from code boundaries, never from a model:
  :class:`PresenceGauge` holds ``thinking`` while any completion through the
  daemon's chat seam is in flight and ``idle`` otherwise; a graceful close sends
  ``draining`` before ``QUIT``. ``offline`` is the server's to set. A server that
  answers ``421`` to ``PRESENCE`` or ``501`` to the mode is recorded once
  (``mesh-presence-unsupported`` / ``mesh-mode-refused``); after a ``421`` that
  connection publishes no more PRESENCE, and the client goes on.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any, Iterator


class PresenceGauge:
    """Gwen's ``thinking`` / ``idle`` from the one boundary that shows it: a completion.

    The daemon wraps every completion through its chat seam in :meth:`busy`; the
    gauge counts the ones in flight (a typed turn, a spoken turn and the judge can
    overlap) and tells the attached client only on an edge: the first in is
    ``thinking``, the last out is ``idle``. No client attached is a no-op, so the
    seam never depends on the mesh being up. Thread-safe.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight = 0
        self._client: Any = None
        #: A client whose ``set_presence`` raised: counted, never raised into the seam.
        self.failures = 0

    def attach(self, client: Any) -> None:
        """Report to *client* (``None`` detaches); it is told the current state now."""
        with self._lock:
            self._client = client
            if client is not None:
                self._tell(client, "thinking" if self._inflight else "idle")

    @property
    def inflight(self) -> int:
        with self._lock:
            return self._inflight

    @contextlib.contextmanager
    def busy(self) -> Iterator[None]:
        self._step(+1)
        try:
            yield
        finally:
            self._step(-1)

    def _step(self, by: int) -> None:
        # The edge is published UNDER the lock: two threads crossing it (the last call
        # ending, the judge starting) are told to the client in the order they happened,
        # so the row can never read idle while a call is in flight (review of 0.25.0).
        with self._lock:
            before = self._inflight
            self._inflight = max(0, before + by)
            edge = (before == 0) != (self._inflight == 0)
            if edge and self._client is not None:
                self._tell(self._client, "thinking" if self._inflight else "idle")

    def _tell(self, client: Any, state: str) -> None:
        """Hand *client* the state; caller holds the lock. ``set_presence`` only takes the
        client's own lock and never calls back here, so the nesting cannot deadlock."""
        try:
            client.set_presence(state)
        except Exception:  # noqa: BLE001  # presence must never fail a completion
            self.failures += 1
