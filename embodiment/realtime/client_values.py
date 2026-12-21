"""The realtime ears' value types: degradation record, close report, config.

Moved out of :mod:`embodiment.realtime.client` (which re-exports every name
here) to keep that module under the line cap; the sections below are the
parts of its design record that describe this code.


The liveness clock — the fourth, and the one with teeth
--------------------------------------------------------
The three deadlines above all bound something that is *starting*. None of them
bounds a session that has already started and then goes quiet, and that is the
failure a voice app actually meets: a pulled cable, a NAT table entry expiring,
a gateway killed on another host. There is no FIN in any of those, so a reader
parked in ``recv`` learns nothing, ever. Left to the transport's defaults the
client would keep-alive at 20 s + 20 s and Gwen would be **deaf for up to 40
seconds with** :attr:`connected` **True and** :meth:`status` **looking
healthy** — which is this repo's third lesson verbatim: a healthy-looking status
is not evidence that anything was heard.

So the clock is named, owned and configured here rather than inherited. It has
**three** terms, not two, and the third is the one that is easy to miss:

* ``ping_interval`` 2.0 s — the peer can vanish the instant after a pong, so a
  whole interval can pass before the question is even asked.
* ``ping_timeout`` 4.0 s — how long the pong has to come back. Deliberately
  twice the interval: the pong comes from a bridge sharing a GPU box with two
  language models and a transcriber, and a momentarily blocked event loop must
  not read as a dead peer.
* ``close_handshake_timeout`` 2.0 s — after the keep-alive gives up, the
  transport still waits for a closing handshake the vanished peer will never
  send. **This was measured, not assumed**: against a deaf peer the age of the
  drop record was 0.6 / 1.4 / 2.4 s for close timeouts of 0.2 / 1.0 / 2.0 s
  with a 0.2 + 0.2 keep-alive — exactly the sum. Left at the transport's own
  10 s default it would dominate the other two, and a carefully argued 6 s
  bound would really have been 16.

Worst case, therefore, **8 s** from a peer vanishing to `events()` ending with
the record on the ledger — :attr:`RealtimeConfig.liveness_bound`, which is the
number a host should read, never one term of it. The three are *chosen*, not
measured, and the quantity they are sized against is a **spoken turn**: the
server confirms a turn boundary after 600 ms of silence and a short exchange is
a few seconds, so 40 s of deafness is several whole turns lost invisibly and 8 s
is at most one. Cost is negligible — a ping frame every 2 s against 48 000
bytes/s of audio.

:meth:`status` publishes the bound (``liveness_bound_s``) beside
``last_event_age_s`` and ``latency_s``, so a host can *see* deafness rather than
infer it. Read ``last_event_age_s`` carefully: keep-alive pongs are handled
inside the transport and never arrive as events, so a large value means only
that nobody has spoken — a silent room is silent. The health claim is the
bound and the drop record, not the age.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Optional

from embodiment.realtime import wire
from embodiment.realtime.client_codes import (
    _DEFAULT_GATEWAY,
    _ENV_KEY,
    _ENV_KEY_FALLBACK,
    _ENV_URL,
    DEFAULT_CLOSE_HANDSHAKE_TIMEOUT,
    DEFAULT_MAX_QUEUE_BYTES,
    DEFAULT_PING_INTERVAL,
    DEFAULT_PING_TIMEOUT,
    DEFAULT_POLL_INTERVAL,
)

# ── values ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RealtimeDegradation:
    """One recorded, host-visible realtime degradation.

    Field-for-field a prefix of :class:`embodiment.loop.LoopDegradation` and
    its siblings, so a host folds ONE shape.
    """

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class CloseReport:
    """What :meth:`RealtimeEars.close` finished, and what it left.

    **The report alone is the truth.** A host is entitled to read this and stop
    — it must never have to cross-check the degradation ledger to learn that a
    shutdown went wrong, because a report that needs corroboration is a report
    that will be believed without it. That was a real defect here: a socket
    whose ``close()`` raised recorded ``realtime-close-incomplete`` on the
    ledger and still returned ``graceful=True``.

    So there are **two specific causes and one summary derived from them**:

    * ``deadline_exceeded`` — the close did not finish inside its budget.
    * ``close_error`` — the writer's teardown or the socket's own ``close()``
      raised. The session is over either way; what is not true is that it ended
      cleanly.
    * ``graceful`` — **not a field**. It is a property, ``not
      deadline_exceeded and not close_error``, precisely so it cannot
      desynchronise from its causes. A summary flag that can disagree with the
      facts beside it is a second source of truth, and the whole point of this
      object is that there is one.

    Keeping both causes rather than collapsing them into the summary is what
    lets a host act: a missed deadline is a slow peer and may be worth
    retrying; a raising socket is a broken one and is not.

    The queued and dropped counts are what was left unfinished — a shutdown
    that reports nothing is a shutdown a host cannot audit.
    """

    queued_frames: int = 0
    queued_bytes: int = 0
    dropped_frames: int = 0
    deadline_exceeded: bool = False
    close_error: bool = False

    @property
    def graceful(self) -> bool:
        """Did the close finish, inside its budget, without raising?"""
        return not self.deadline_exceeded and not self.close_error

    def to_dict(self) -> dict[str, Any]:
        return {
            "graceful": self.graceful,
            "queued_frames": self.queued_frames,
            "queued_bytes": self.queued_bytes,
            "dropped_frames": self.dropped_frames,
            "deadline_exceeded": self.deadline_exceeded,
            "close_error": self.close_error,
        }


@dataclass(frozen=True)
class RealtimeConfig:
    """What one session runs under. Every field is a default, not a discovery.

    ``gateway_url`` is the origin discovery reads and, unless ``realtime_url``
    overrides it, the origin the session dials — same host, same port, scheme
    lifted to ``ws``/``wss``. ``realtime_url`` exists for a deployment that
    fronts the two routes separately; empty means *same origin*, which is the
    rule and what the rig runs.

    ``api_key`` carries ``repr=False``: the one place a secret is easy to leak
    is a dataclass's free repr.
    """

    gateway_url: str = _DEFAULT_GATEWAY
    realtime_url: str = ""
    api_key: str = field(default="", repr=False)
    language: str = wire.LANGUAGE
    aec_mode: str = wire.AEC_MODE
    input_sample_rate: int = wire.INPUT_SAMPLE_RATE
    discovery_deadline: float = 5.0
    handshake_deadline: float = 10.0
    close_deadline: float = 5.0
    ping_interval: float = DEFAULT_PING_INTERVAL
    ping_timeout: float = DEFAULT_PING_TIMEOUT
    #: Bounds the WebSocket CLOSING handshake — distinct from ``close_deadline``,
    #: which bounds :meth:`RealtimeEars.close` itself. This one is a term of the
    #: liveness bound; that one is a term of shutdown.
    close_handshake_timeout: float = DEFAULT_CLOSE_HANDSHAKE_TIMEOUT
    max_queue_bytes: int = DEFAULT_MAX_QUEUE_BYTES
    poll_interval: float = DEFAULT_POLL_INTERVAL

    @property
    def liveness_bound(self) -> float:
        """Worst-case seconds between a peer vanishing and this client knowing.

        All three terms, because all three elapse in sequence: one whole
        ``ping_interval`` (the peer can die the instant after a pong), one whole
        ``ping_timeout``, and then ``close_handshake_timeout`` waiting for a
        close frame that never comes. This is the number a host should read;
        any single term of it understates the deafness.
        """
        return (
            float(self.ping_interval)
            + float(self.ping_timeout)
            + float(self.close_handshake_timeout)
        )

    @classmethod
    def from_env(
        cls, env: Optional[Mapping[str, str]] = None, **overrides: Any
    ) -> "RealtimeConfig":
        """Resolve from an environment mapping; *overrides* win over both.

        ``EMBODIMENT_GATEWAY_KEY`` is this package's own name and takes
        precedence; ``CULTURE_VLLM_API_KEY`` is the mesh-wide fallback so a box
        already configured for its lobes gateway needs no second variable. No
        key resolves to the empty string, never to an error — whether the
        gateway's gate is armed is the gateway's business, and a refusal is a
        named degradation, not a missing-configuration exception.
        """
        if env is None:  # pragma: no cover - exercised by the live dial only
            import os

            env = os.environ
        base = cls(
            gateway_url=env.get(_ENV_URL) or _DEFAULT_GATEWAY,
            api_key=env.get(_ENV_KEY) or env.get(_ENV_KEY_FALLBACK) or "",
        )
        return replace(base, **overrides) if overrides else base
