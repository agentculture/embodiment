"""Shared constants, value types and the frame-callback alias of the audio endpoint seam.

Moved out of :mod:`embodiment.audio.endpoint` (which re-exports every name
here) so that module stays under the repository's line cap; see its
docstring for the design of the seam itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

#: The one frame format every :class:`AudioEndpoint` speaks, in and out.
#: Matches :data:`embodiment.audio.features.SAMPLE_RATE_HZ`.
SAMPLE_RATE_HZ = 24000

#: pcm16 == 2 bytes/sample.
SAMPLE_WIDTH_BYTES = 2

#: Mono only. A stereo endpoint downmixes at its own boundary.
CHANNELS = 1

#: :meth:`NullEndpoint.status`'s degradation code: there is no real ear or
#: mouth behind this instance. Named so a host inspecting ``status()`` can
#: tell "endpoint present but degraded" apart from "no endpoint was ever
#: configured", which is exactly what :class:`NullEndpoint` stands in for.
DEGRADED_NO_ENDPOINT = "endpoint-null"


@dataclass(frozen=True)
class EndpointDegradation:
    """One recorded, host-visible transition (C3) when an endpoint stops working.

    ``code`` names the fault a host would look for (module-name-prefixed by
    convention — see concrete endpoints for their own prefixes);  ``reason``
    is a short, speech-free description (never audio content, never a device
    name pulled from unchecked user input).
    """

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class EndpointCloseReport:
    """What :meth:`AudioEndpoint.close` actually managed within its deadline (C3/lesson 6).

    ``capture_thread_stopped``/``writer_thread_stopped`` are ``True`` only
    when that thread was confirmed stopped (or was never running) before the
    deadline elapsed — never assumed. ``samples_discarded`` is what
    :meth:`~AudioEndpoint.stop_playback` reported when ``close`` invoked it as
    its first step. ``elapsed_s`` is the real time ``close`` actually took, so
    a caller can tell "honoured the deadline" from "ran over it and gave up
    anyway" — both are honest outcomes; only the second is the same object
    silently pretending it did not happen. ``streams_close_failed`` (round 3)
    is how many of this endpoint's underlying streams raised while being
    stopped/closed DURING this ``close`` call — previously that only bumped a
    generic error counter, against this dataclass's own "what could not be is
    reported there" promise. ``children_unreaped`` (round 7b) is how many
    child processes this ``close`` could not confirm dead even after
    escalating to SIGKILL — left as zombies until a LATER stop/close
    happens to reap them, rather than silently forgotten. Both default to
    ``0`` so an implementation that has no such concept (or another endpoint
    that constructs this report, e.g. a remote/browser endpoint with no
    local stream or child process to fail) never has to name an argument it
    has nothing to say about.
    """

    capture_thread_stopped: bool
    writer_thread_stopped: bool
    samples_discarded: int
    elapsed_s: float
    streams_close_failed: int = 0
    children_unreaped: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "capture_thread_stopped": self.capture_thread_stopped,
            "writer_thread_stopped": self.writer_thread_stopped,
            "samples_discarded": self.samples_discarded,
            "elapsed_s": self.elapsed_s,
            "streams_close_failed": self.streams_close_failed,
            "children_unreaped": self.children_unreaped,
        }


#: A capture callback: called with one chunk of pcm16/mono/24 kHz bytes per
#: delivery. Endpoints call this synchronously from whatever thread frames
#: arrive on; a callback that raises must never be allowed to kill that
#: thread (concrete endpoints catch and record — see
#: :mod:`embodiment.audio.host`).
FrameCallback = Callable[[bytes], None]
