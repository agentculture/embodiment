"""The realtime ears' degradation vocabulary, redaction marker and wait defaults.

Moved out of :mod:`embodiment.realtime.client` (which re-exports every name
here) to keep that module under the line cap; the sections below are the
parts of its design record that describe this code.


Every wait is bounded
---------------------
Discovery, the handshake and the close each take a caller-set deadline.
The defaults are *chosen*, not measured, except where noted:

* ``discovery_deadline`` 5.0 s. ``GET /capabilities`` is computed in-process by
  the gateway with no model call behind it; measured on this rig it answers in
  12–37 ms over five samples. 5 s is two orders of magnitude of headroom, which
  is what a deadline should be — large enough that it never fires on a healthy
  box, small enough that a wedged one is noticed inside one human breath.
* ``handshake_deadline`` 10.0 s. Bounds a TCP connect, the gateway's relay to
  its local bridge, and the bridge allocating a session. Chosen, not measured:
  the live dial in the test suite is the only sample.
* ``close_deadline`` 5.0 s, and a caller may pass a smaller one per call.

The load-bearing rule these obey: *a clock sized against the wrong quantity
silently becomes the measurement.* None of these three bounds a model
completion, so none of them can censor one.
"""

from __future__ import annotations

from embodiment.realtime import wire
from embodiment.safe_reason import MAX_DESCRIPTION_CHARS

# ── the degradation vocabulary ───────────────────────────────────────────────
#
# One code per fault a host would look for, each naming the fault rather than
# its symptom: a gateway that never advertised the lane is not "connection
# failed", and a lane declared off on this box is not "not configured".

#: Discovery reached the gateway and no session lane was advertised at all.
ADVERT_ABSENT = "realtime-advert-absent"
#: The lane is declared off on this box. The record names the peer that hosts
#: it, when the gateway referred one — the session never crosses machines, so
#: a referral is information for the operator, not a route this client takes.
ROLE_INFEASIBLE = "realtime-role-infeasible"
#: Discovery could not be completed: DNS, a refused port, a timeout, a non-2xx.
DISCOVERY_FAILED = "realtime-discovery-failed"
#: Discovery answered with something that was not a capabilities object.
DISCOVERY_MALFORMED = "realtime-discovery-malformed"
#: The gateway serves no audio surface at all (a text-only fleet).
AUDIO_NOT_CONFIGURED = "realtime-audio-not-configured"
#: The route exists and the handshake was not one — a protocol-level refusal.
UPGRADE_REQUIRED = "realtime-upgrade-required"
#: The gateway's bearer gate refused the key, or there was none to send.
UNAUTHORIZED = "realtime-unauthorized"
#: The handshake failed for a reason with its own name above: a dead port, a
#: reset, an unclassified status.
HANDSHAKE_FAILED = "realtime-handshake-failed"
#: The handshake did not complete inside its deadline.
HANDSHAKE_TIMEOUT = "realtime-handshake-timeout"
#: An established session ended without this client closing it.
SESSION_DROPPED = "realtime-session-dropped"
#: A frame arrived that was not a JSON object. The session stays open.
FRAME_MALFORMED = "realtime-frame-malformed"
#: The server reported a named error event. The reason carries the code.
SERVER_ERROR = "realtime-server-error"
#: Captured audio was discarded because the send queue was at its bound.
AUDIO_DROPPED = "realtime-audio-dropped"
#: Something that was not a buffer of bytes was handed to :meth:`send_audio`.
AUDIO_NOT_BYTES = "realtime-audio-not-bytes"
#: Audio or events were asked for after the session was lost or shut.
NOT_CONNECTED = "realtime-not-connected"
#: The ``websockets`` transport could not be imported.
TRANSPORT_MISSING = "realtime-transport-missing"
#: :meth:`close` hit its deadline with work still outstanding.
CLOSE_INCOMPLETE = "realtime-close-incomplete"

#: What replaces the key anywhere it would otherwise be written down.
REDACTED = "[redacted]"

#: Reasons are bounded: a server can hand back a large body and a record is a
#: line in a ledger, not a transcript of the failure.
#:
#: DERIVED from the thing it has to be able to hold, not picked: a whole
#: ``describe_exception`` description plus this module's own prose around it.
#: At the flat 240 it started as, the longest prefix here — "session ended
#: without a local close (…)" — plus a 4-deep cause chain of long class names
#: clipped the tail off the description, and the tail is where the fingerprint
#: is. Truncating a reason down to something that can no longer be correlated
#: is the quiet half of losing it.
_MAX_REASON_LEN = MAX_DESCRIPTION_CHARS + 120

#: How many degradation records one session keeps (review finding 15, PR
#: #87). Every repeating fault records once, so the ledger is short in
#: practice; the bound is what keeps :meth:`RealtimeEars.status` a payload
#: rather than a log if a new code ever repeats. Evictions are counted.
MAX_DEGRADATIONS = 64

#: Five seconds of wire audio at the declared rate — derived, not picked.
_QUEUE_SECONDS = 5
DEFAULT_MAX_QUEUE_BYTES = wire.INPUT_SAMPLE_RATE * wire.BYTES_PER_SAMPLE * _QUEUE_SECONDS

#: How long the writer sleeps when the queue is empty. Well under one 32 ms VAD
#: chunk, so a poll can never be the reason a turn boundary moves.
DEFAULT_POLL_INTERVAL = 0.01

#: The liveness clock — see the module docstring. Sized against a SPOKEN TURN,
#: not against a network, and summing to an 8 s worst case where the transport's
#: own defaults sum to 40 s of silent deafness.
DEFAULT_PING_INTERVAL = 2.0
#: Twice the interval on purpose. The pong comes from a bridge that shares a GPU
#: box with two language models and a transcriber, and a blocked event loop must
#: not read as a dead peer.
DEFAULT_PING_TIMEOUT = 4.0
#: The THIRD term, and the one that is easy to miss: after the keep-alive gives
#: up, the transport still waits this long for a closing handshake the vanished
#: peer will never send. Measured on a deaf peer, the age of the drop record is
#: ping_interval + ping_timeout + this, exactly — 0.2/0.2/{0.2,1.0,2.0} produced
#: 0.6/1.4/2.4 s. Left at the transport's own 10 s default it would DOMINATE the
#: other two and a carefully argued 6 s bound would really be 16.
DEFAULT_CLOSE_HANDSHAKE_TIMEOUT = 2.0

_ENV_KEY = "EMBODIMENT_GATEWAY_KEY"
_ENV_KEY_FALLBACK = "CULTURE_VLLM_API_KEY"
_ENV_URL = "EMBODIMENT_GATEWAY_URL"
_DEFAULT_GATEWAY = "http://localhost:8001"
