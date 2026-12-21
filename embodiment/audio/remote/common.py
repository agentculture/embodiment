"""Constants, degradation codes and config of the browser ear.

Moved out of :mod:`embodiment.audio.remote` (which re-exports every name here) to keep that
module under the line cap.

"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass

from embodiment.audio.endpoint import SAMPLE_RATE_HZ, SAMPLE_WIDTH_BYTES

#: ``websockets`` could not be imported (an approved but optional-at-runtime
#: transport — see the lazy import inside :meth:`RemoteEndpoint.attach`).
DEGRADED_TRANSPORT_MISSING = "audio-remote-transport-missing"


#: The listening socket itself could not be opened (port in use, no
#: permission, an unreachable host).
DEGRADED_BIND_FAILED = "audio-remote-bind-failed"


#: The server thread did not confirm it was listening inside its start
#: deadline.
DEGRADED_START_TIMEOUT = "audio-remote-start-timeout"


#: Constructed with an empty secret. Every connection is refused (fail
#: closed), never accepted unauthenticated.
DEGRADED_NO_SECRET = "audio-remote-no-secret-configured"  # nosec B105 - a code, not a password


#: The first message after the handshake was missing, malformed, the wrong
#: ``type``, or carried a secret that did not match — or the deadline for it
#: elapsed with nothing arriving. One code for all four: the host-visible
#: fact is "this peer never authenticated", not which sub-case it was.
DEGRADED_UNAUTHORIZED = "audio-remote-unauthorized"


#: A connecting client sent ``?secret=...`` on the connect URL. Never read
#: for authentication (round 2: a URL is the wrong place for a credential —
#: see the module docstring) but counted so a client still doing this the
#: log-leaking way is visible.
DEGRADED_SECRET_IN_URL = "audio-remote-secret-in-url"  # nosec B105 - a code, not a password


#: A ``play()`` chunk was refused because the playback buffer is full.
DEGRADED_PLAYBACK_OVERFLOW = "audio-remote-playback-overflow"


#: The ``type`` of the one JSON message :meth:`RemoteEndpoint._authenticate`
#: accepts, and the only message processed before it returns ``True``.
AUTH_EVENT_TYPE = "auth"


#: The query parameter name a misconfigured client might still carry a
#: secret in. Never read for authentication (see module docstring) — its
#: presence is only ever counted, under :data:`DEGRADED_SECRET_IN_URL`.
SECRET_QUERY_PARAM = "secret"  # nosec B105 - a parameter name, not a password


#: How long :meth:`RemoteEndpoint._authenticate` waits, after the WebSocket
#: handshake completes, for the one ``{"type": "auth", ...}`` message before
#: giving up and refusing the connection. A judgement call: generous for a
#: browser tab that dials in and immediately sends its one auth frame, small
#: enough that a connection that never authenticates is not held open
#: indefinitely.
_DEFAULT_AUTH_DEADLINE_S = 5.0


#: How long the WebSocket opening handshake itself (from the TCP accept
#: through the ``101`` response) is allowed to take — explicitly passed to
#: ``serve()`` as ``open_timeout`` rather than left at the library's own
#: unstated default (this repo's own lesson: a clock nobody named becomes the
#: measurement), and — round 5 — sized against what it actually bounds
#: rather than inherited from that library default: an HTTP upgrade over a
#: LAN or a tailnet is ONE round trip, not the multi-hop, possibly-congested
#: path the library's 10 s assumes nothing about. 3.0 s is generous for one
#: round trip on a healthy local link and small enough that an aborted
#: handshake (round 4 finding 1) only ever costs a later peer a few seconds,
#: not the better part of a human breath. Still a per-endpoint config field:
#: an operator on a slower link (a real WAN hop, not the LAN/tailnet this
#: default assumes) raises it explicitly rather than this default silently
#: covering for them.
_DEFAULT_HANDSHAKE_OPEN_TIMEOUT_S = 3.0


#: Round 4 finding 1's backstop. ``process_response`` (see
#: :meth:`RemoteEndpoint._process_response`) releases a pending claim
#: IMMEDIATELY for the common case — the peer's disconnect was already
#: noticed by the time that hook runs. It cannot cover every case: a peer
#: that disconnects in the narrow window between that check and the
#: server's actual attempt to WRITE the ``101`` response fails OUTSIDE any
#: hook this module can register, landing in the ``websockets`` library's
#: own bare aborted-handshake path with no callback at all (confirmed by a
#: reproduction: forcing an RST immediately after sending a well-formed
#: upgrade request left the claim held with ``process_response`` never
#: firing). So a pending claim older than the handshake's own bound is ALSO
#: treated as abandoned by the next ``process_request`` call — this margin
#: is the slack added on top of :data:`_DEFAULT_HANDSHAKE_OPEN_TIMEOUT_S`,
#: sized (round 5) for the library's own bookkeeping between "handshake
#: failed" and this process's next ``process_request`` call landing, not for
#: network latency (that is what the timeout above already bounds) — 0.5 s
#: is comfortably more than that bookkeeping needs on a healthy host, small
#: enough that the total worst case (3.5 s) stays a handful of seconds, not
#: the 11 s the pre-round-5 default (10 s + 1 s) cost every legitimate peer
#: behind one aborted handshake.
_PENDING_CLAIM_MARGIN_S = 0.5


#: The rate :attr:`RemoteEndpoint.sample_rate` reports — what
#: :meth:`AudioEndpoint.start_capture`'s ``on_frame`` callback actually
#: receives from THIS endpoint. Unlike :class:`~embodiment.audio.host.HostEndpoint`
#: (which resamples from whatever rate the device negotiates and reports that
#: chosen rate), this endpoint never resamples: a browser encodes
#: ``input_audio_buffer.append`` at the fixed wire contract rate
#: (:data:`~embodiment.realtime.wire.INPUT_SAMPLE_RATE`, itself
#: :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ`), and what
#: :meth:`_on_append` hands ``on_frame`` is that base64 payload decoded
#: byte-for-byte — so the delivered rate IS the wire rate, always, not a
#: measurement.
_REMOTE_SAMPLE_RATE_HZ = SAMPLE_RATE_HZ


#: How long :meth:`RemoteEndpoint.attach` waits for the server thread to
#: confirm it is listening (or has failed) before giving up and recording
#: :data:`DEGRADED_START_TIMEOUT`. A judgement call: generous for a bind that
#: should be near-instant on a healthy host, small enough that a genuinely
#: wedged start is noticed inside one human breath.
_DEFAULT_START_DEADLINE_S = 5.0


#: The default :meth:`RemoteEndpoint.detach` deadline — ``detach`` has no
#: caller-supplied deadline in the Protocol, unlike ``close``. A judgement
#: call, generous enough that a live send in flight finishes.
_DEFAULT_DETACH_DEADLINE_S = 5.0


#: Seconds of 24 kHz pcm16 audio the playback FIFO holds before a NEW
#: ``play()`` chunk is refused. The same judgement call and rationale as
#: :data:`embodiment.audio.host._PLAYBACK_BUFFER_SECONDS`: generous enough
#: that no realistic reply should ever hit it (~5.76 MB), small enough that a
#: stuck peer cannot grow this module's memory without bound.
_PLAYBACK_BUFFER_SECONDS = 120.0


#: The sender never hands the socket more than this much audio in one
#: outbound frame — what makes :meth:`RemoteEndpoint.stop_playback` actually
#: cut rather than merely stop queueing more (mirrors
#: :data:`embodiment.audio.host._WRITE_SLICE_MS`). 20 ms, the low end of the
#: brief's stated 20-40 ms range.
_WRITE_SLICE_MS = 20


_SLICE_SAMPLES = max(1, int(SAMPLE_RATE_HZ * _WRITE_SLICE_MS / 1000.0))


_SLICE_BYTES = _SLICE_SAMPLES * SAMPLE_WIDTH_BYTES


#: How far ahead of the peer's estimated playout clock the sender may run (device voice,
#: d8). The sender used to hand the socket a whole reply in one burst, so ``playing`` went
#: false while the device was still sounding it (the voice then recorded
#: ``voice-pace-stalled``) and a barge-in had nothing left here to cut. Paced, at most this
#: much audio is on the wire or in the browser's player beyond what has already sounded:
#: enough to ride out a network hiccup, small enough that a stop cancels little.
_PLAYBACK_LEAD_S = 0.25


#: How long after a chunk arrives on an idle peer it starts sounding: the cited lobes player
#: starts a new run that far ahead of now (``DEFAULT_JITTER_BUFFER_MS``, 150 ms), so the
#: playout clock starts there too and ``playing`` does not end before the device does.
_PEER_JITTER_S = 0.15


#: The server event a stop sends the peer, so it drops what it has scheduled. The name the
#: cited lobes player already documents for the barge-in half a client owes the server
#: (``web/src/audio/lobes/audio-playback.ts``, ``DeltaPlayer.stop``).
INTERRUPTED_EVENT_TYPE = "response.interrupted"


#: How long the sender loop's wait for new playback data is bounded to before
#: re-checking state, even with nothing to wake it — the same discipline as
#: ``host.py``'s ``_POLL_INTERVAL_S``, so a lost wakeup cannot park the
#: sender forever.
_SENDER_POLL_S = 0.2


#: How long a peer-less sender pauses between attempts to find a connection
#: before retrying, once audio is already queued and waiting for a browser to
#: attach.
_NO_PEER_RETRY_S = 0.05


#: How many ``_enqueue_control`` sends (currently: one per ``session.update``
#: echo) may be in flight at once (round 4 finding 3). Derived from the
#: quantity it bounds, not picked independently (wave 1 lesson 1): a control
#: reply is ONE small JSON frame, so a healthy peer never has more than one
#: or two outstanding at a time — this cap only ever engages against a burst
#: aimed at a peer that never reads, where an unbounded fire-and-forget task
#: per message would otherwise pile up without limit. A NEW send past the cap
#: is dropped and counted (``control_sends_dropped``), never queued.
_MAX_INFLIGHT_CONTROL_SENDS = 4


def _new_id(prefix: str) -> str:
    """A short, non-secret identifier. Never derived from anything client-supplied."""

    return f"{prefix}_{secrets.token_hex(12)}"


def _timestamp_ms() -> int:
    return int(time.time() * 1000)


def _slices(data: bytes, size: int) -> list[bytes]:
    """*data* cut into ``size``-byte pieces, the last one possibly shorter."""
    if size <= 0:
        return [data]
    return [data[i : i + size] for i in range(0, len(data), size)]


@dataclass(frozen=True)
class RemoteEndpointConfig:
    """What one :class:`RemoteEndpoint` listens as.

    ``secret`` is required to actually accept a connection — an empty value
    is a valid, honest construction (a caller building the object before a
    secret is provisioned) but leaves the endpoint permanently refusing
    (:data:`DEGRADED_NO_SECRET`), never accepting unauthenticated.
    """

    secret: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    start_deadline: float = _DEFAULT_START_DEADLINE_S
    auth_deadline: float = _DEFAULT_AUTH_DEADLINE_S
    handshake_open_timeout: float = _DEFAULT_HANDSHAKE_OPEN_TIMEOUT_S
    ping_interval: float = 20.0
    ping_timeout: float = 20.0
    close_handshake_timeout: float = 5.0
