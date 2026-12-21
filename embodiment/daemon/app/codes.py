"""embodiment.daemon.app.codes, split out of :mod:`embodiment.daemon.app`.

The daemon app's bounds and degradation codes, the transcript kinds, and the small
renderers every part of the app uses (a safe name, a safe reason, an exception).
"""

from __future__ import annotations

import math
import threading
from typing import Callable, Optional

from embodiment import safe_reason
from embodiment.daemon.app.names import MAX_REASON_CHARS
from embodiment.voice import BARGE_IN_BOUND_S

#: The longest fact the tool will store. A **judgement call**: a spoken fact
#: is a sentence or two, and a model handing over a kilobyte has misunderstood
#: what it was asked to keep rather than found something worth keeping.
REMEMBER_FACT_MAX_CHARS = 2000

#: How many turns' timings :meth:`DaemonApp.status` keeps, so a reader can
#: compute a median and a p90 from status alone without a log pipeline. A
#: **judgement call**: twenty is a few minutes of conversation, enough for a
#: p90 to mean something and small enough that the snapshot stays a snapshot.
RECENT_TURNS = 20

#: What replaces a secret found inside a model reply. The same spelling
#: :data:`embodiment.realtime.client.REDACTED` uses, so the two surfaces read
#: alike in a log — pinned by a test rather than trusted to stay in step. It
#: is a marker a person can act on, not an empty string that would leave a
#: reply reading as though nothing had happened.
REPLY_REDACTED = "[redacted]"

#: The whole ear teardown's bound, in seconds — stopping capture, re-pointing
#: the voice, detaching and closing one endpoint. **Derived from what it
#: bounds**: those are device calls measured in tens of milliseconds, and the
#: host endpoint's own close report on this rig runs 0.09–0.16 s, so 1.0 s is
#: roughly six times the measured worst case. It is not a performance target;
#: it is the point past which a handover stops waiting for a device that is
#: not answering, because the operator asked for a different ear and holding
#: the ear lock for a dead one serves nobody.
TEARDOWN_DEADLINE_S = 1.0

#: How long :meth:`DaemonApp._barge_in` waits for the speaker to actually
#: stop, in seconds. **Derived from the bound the voice itself states**
#: (:data:`embodiment.voice.BARGE_IN_BOUND_S`) plus a small margin for the
#: hand-off to the helper thread — a waiter must not expire before the thing
#: it waits on was allowed to finish, which is the mistake the ears-close
#: clock already made once. The measured reality is far under it: t7 round 5
#: puts the endpoint's own stop at 1 ms.
BARGE_IN_STOP_MARGIN_S = 0.05
BARGE_IN_STOP_BOUND_S = BARGE_IN_BOUND_S + BARGE_IN_STOP_MARGIN_S

#: How long a silence the warm-up plays at attach, in seconds. A **judgement
#: call**: long enough that the endpoint really starts its player (and so
#: really runs its link check), short enough to be inaudible and to cost
#: nothing on the attach path. Played at the protocol's playback rate, which
#: is fixed at :data:`~embodiment.audio.endpoint.SAMPLE_RATE_HZ` — unlike the
#: CAPTURE rate, which is the ear's to declare and is never assumed here.
WARMUP_SILENCE_S = 0.1

#: How many late frames from a displaced ear are expected rather than wrong.
#: The handover guarantees at least one — the endpoint's capture thread can
#: already be inside a callback when its ear is retired — and a real capture
#: buffer is tens of milliseconds, so 16 frames (~0.3 s at 20 ms) is a
#: **judgement call** sized to "the thread noticed", not to any measurement.
#: Below it: counted and published. Above it: an ear that will not stop, which
#: is a fault and goes in the ledger.
_STALE_FRAME_TOLERANCE = 16

#: How much longer than the client's own bound this module waits for it. A
#: **judgement call**: enough that a client answering inside its bound always
#: wins, small enough that a client ignoring it is not waited out.
_EARS_CLOSE_GRACE_S = 0.25

#: How many traced played-audio feature frames one :meth:`DaemonApp.pump` may
#: publish. A **judgement call**: the voice's own buffer holds at most 2048
#: frames, and 256 per tick (≈10 ticks to drain a full buffer at the default
#: 0.5 s poll) bounds how long one pump can spend publishing.
MAX_FEATURE_DRAIN = 256

# ── the degradation vocabulary this module owns (C3) ─────────────────────────

#: ``main()`` could not build one of its own parts; the daemon runs degraded.
APP_BOOTSTRAP_DEGRADED = "app-bootstrap-degraded"
#: The ears client answered ``connect() is False`` — a dead or refusing gateway.
APP_EARS_UNAVAILABLE = "app-ears-unavailable"
#: The event stream ended while the daemon was still meant to be listening.
APP_EARS_STREAM_ENDED = "app-ears-stream-ended"
#: The ears thread itself failed; the daemon keeps running, deaf.
APP_EARS_THREAD_FAILED = "app-ears-thread-failed"
#: A handover changed the ear's rate, so the session was re-dialled to declare it.
APP_EARS_REDIALLED = "app-ears-redialled"
#: An endpoint could not say what rate it delivers; the wire default was declared.
APP_EAR_RATE_UNKNOWN = "app-ear-rate-unknown"
#: The CLIENT reported its own close as not graceful — its answer, not our clock.
APP_EARS_CLOSE_INCOMPLETE = "app-ears-close-incomplete"
#: The gateway sent an ``error`` event — an STT fault, said out loud by lobes.
APP_STT_ERROR = "app-stt-error"
#: A frame arrived that did not decode to a known event.
APP_STT_FRAME_MALFORMED = "app-stt-frame-malformed"
#: No audio endpoint could be built; a :class:`NullEndpoint` stands in.
APP_NO_ENDPOINT = "app-no-audio-endpoint"
#: A second ear displaced the first (``preempt_ear`` policy).
APP_EAR_PREEMPTED = "app-ear-preempted"
#: A second ear was turned away (``preempt_ear`` off).
APP_EAR_REFUSED = "app-ear-refused"
#: Attaching an ear failed; nothing is attached.
APP_EAR_ATTACH_FAILED = "app-ear-attach-failed"
#: Detaching an ear raised; it is dropped anyway.
APP_EAR_DETACH_FAILED = "app-ear-detach-failed"
#: A captured frame could not be forwarded to the ears.
APP_CAPTURE_FAILED = "app-capture-failed"
#: A captured frame arrived with no realtime session to send it to.
APP_FRAMES_NO_SESSION = "app-frames-no-session"
#: The realtime client REFUSED a frame — ``send_audio`` returned False: the
#: session is gone, or its send queue is full. Counted apart from a forwarded
#: frame (review finding 12): a callback that counted every non-raising call
#: as forwarded made a deaf session look like a busy one.
APP_FRAMES_REFUSED = "app-frames-refused"
#: The model called ``remember`` with something that could not be stored.
APP_REMEMBER_REFUSED = "app-remember-refused"
#: The model called ``forget`` with an id that could not be archived: not an
#: id, unknown, already archived, or the store failed. Counted with a fixed
#: reason token; the id the model supplied is never in the record.
APP_FORGET_REFUSED = "app-forget-refused"
#: The reply that followed a tool round had nothing this voice can say, and
#: the daemon spoke the fixed sentence the tool result licenses instead. The
#: record names the tool and a character count — never the reply.
APP_TOOL_REPLY_UNSPOKEN = "app-tool-reply-unspoken"
#: The wall clock the prompt line reads from raised; the turn ran without
#: the line. A prompt with no time in it is a recorded absence, not a crash.
APP_CLOCK_FAILED = "app-clock-failed"
#: A model reply or summary came back with a secret inside it and was
#: scrubbed before it reached anything that keeps or speaks text.
APP_REPLY_SECRET_SCRUBBED = "app-reply-secret-scrubbed"  # nosec B105 - a code, not a secret
#: An ear's teardown did not finish inside :data:`TEARDOWN_DEADLINE_S`. The
#: handover went ahead anyway; the endpoint is kept for a later close to retry.
APP_EAR_TEARDOWN_TIMEOUT = "app-ear-teardown-timeout"
#: The speaker did not stop inside :data:`BARGE_IN_STOP_BOUND_S`. The turn is
#: already marked superseded, so the reply will not be spoken either way.
APP_BARGE_IN_STOP_TIMEOUT = "app-barge-in-stop-timeout"

#: A recall, or the render of one, failed outright.
APP_RECALL_FAILED = "app-recall-failed"
#: A typed turn named an earlier conversation the history does not list (d5).
APP_CONVERSATION_NOT_FOUND = "conversation-not-found"
#: The conversation's persona is not in the store (deleted, or never there): the turn
#: answers nothing of its own and says so (:data:`PERSONA_MISSING_TEXT`); a typed turn
#: is refused before it writes anything. Never silently the built-in persona (t11).
APP_PERSONA_MISSING = "app-persona-missing"
#: A spoken reply was longer than the voice speaks: :func:`split_sentences` caps one
#: reply at :data:`embodiment.voice.MAX_REPLY_CHARS` characters and ``MAX_SENTENCES``
#: sentences, and the rest was never said. Recorded with counts only (t11: no persona's
#: length setting lifts the cap, and the cut is not silent).
APP_REPLY_TRUNCATED = "app-reply-truncated"
#: The persona store degraded (an unreadable file, a dropped record): the store's
#: own fixed reason token, never a persona's text.
APP_PERSONAS_DEGRADED = "app-personas-degraded"
#: The operator's personas, beside the other private state files (0600, personas.py).
PERSONAS_FILENAME = "personas.json"
#: What a turn says when its conversation's persona is gone: fixed text, no model call.
PERSONA_MISSING_TEXT = "הפרסונה של השיחה הזאת נמחקה, ולכן אני לא עונה. בחרו פרסונה אחרת לשיחה."
#: At most this many conversations keep a chosen persona in memory; the oldest is
#: dropped first and read back from its transcript when it is continued.
CONVERSATION_PERSONAS_KEPT = 256


#: The host endpoint's own code for a sink that is turned down or system-muted
#: (t7 round 8). Written out rather than imported: the import-graph rule
#: (t7 criterion 3) allows this module to import ``embodiment.audio.host``
#: inside :func:`main` only, so a module-level import of the constant is not
#: available here. ``tests/test_daemon_app.py`` pins the two against each
#: other, which is where the drift would otherwise hide.
ENDPOINT_PLAYBACK_QUIET = "audio-host-playback-quiet"
#: A displaced ear is STILL delivering frames well after the handover — an ear
#: that will not stop. The first few late frames are guaranteed by the handover
#: design and are only counted; this code is for the count that keeps growing.
APP_FRAME_FROM_STALE_EAR = "app-frame-from-stale-ear"
#: The feature extractor failed on captured or played audio.
APP_FEATURES_FAILED = "app-features-failed"
#: The transcript the ear delivered was not text. Still a degradation: the
#: wire says a transcript is a string, so anything else is a fault, not a
#: quiet room.
APP_TRANSCRIPT_NOT_TEXT = "app-transcript-not-text"
#: The turn queue was full; this utterance was dropped rather than queued.
APP_TURN_QUEUE_FULL = "app-turn-queue-full"
#: The turn path itself failed. The daemon keeps running.
APP_TURN_FAILED = "app-turn-failed"
#: A bus publish raised. The event is lost; the turn is not.
APP_PUBLISH_FAILED = "app-publish-failed"
#: The dashboard server could not start; the daemon runs without it.
APP_HTTP_UNAVAILABLE = "app-http-unavailable"
#: Something was still unfinished when the shutdown deadline expired.
APP_SHUTDOWN_INCOMPLETE = "app-shutdown-incomplete"
#: Something was asked of the app after it closed.
APP_CLOSED = "app-closed"
#: ``EMBODIMENT_RECALL_MODE`` named a mode this daemon does not run; the
#: default (semantic) is kept and the value itself is never recorded.
APP_RECALL_MODE_UNKNOWN = "app-recall-mode-unknown"
#: The drain worker's own fault (not a batch's): a pass raised past the
#: drain's own never-raise, or the worker thread could not start.
APP_DRAIN_FAILED = "app-drain-failed"
#: The vector cache said it could not read or persist itself (t4 keeps these
#: as a plain list; this is where they reach the ledger).
APP_VECTOR_CACHE_DEGRADED = "app-vector-cache-degraded"
#: A typed turn could not get the conversation within its bound — a voice
#: turn held it — and answered nothing rather than racing the session.
APP_TEXT_TURN_BUSY = "app-text-turn-busy"
#: A typed turn's late memory follow-up had no turn left to attach to.
APP_TEXT_FOLLOW_UP_UNROUTED = "app-text-follow-up-unrouted"


#: What one delivered transcript turned out to be. :func:`classify_transcript`
#: is the ONE place the test is written; both entry points read its answer.
TRANSCRIPT_SPEECH = "speech"
TRANSCRIPT_EMPTY = "empty"
TRANSCRIPT_NOT_TEXT = "not-text"

_SAFE_NAME_FALLBACK = "ear"


def classify_transcript(text: object) -> str:
    """What the ear delivered: :data:`TRANSCRIPT_SPEECH`, ``EMPTY`` or ``NOT_TEXT``.

    The ONE place the test lives, read by both
    :meth:`DaemonApp.submit_transcript` and :meth:`DaemonApp.run_turn`, so the
    queued path and a direct call can never disagree about what counts as
    something to answer. Pure: it counts nothing, publishes nothing and
    records nothing.

    "Empty" is whitespace-only by ``str.strip``, which also covers the
    separators ``str.splitlines`` honours (U+0085, U+2028, U+2029) — a commit
    made of nothing but those is a quiet room, not an utterance.
    """
    if not isinstance(text, str):
        return TRANSCRIPT_NOT_TEXT
    return TRANSCRIPT_SPEECH if text.strip() else TRANSCRIPT_EMPTY


def _safe_name(value: object) -> str:
    """One sanitiser for every ear name: the ``[A-Za-z0-9._-]`` charset, capped."""
    return safe_reason.safe_label(value, fallback=_SAFE_NAME_FALLBACK)


def _as_text(value: object) -> str:
    """*value* as text: a string as it is, ``None`` as empty, anything else via ``str``."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


def _safe_reason_text(value: object) -> str:
    """One sanitiser for every reason this module records."""
    return safe_reason.scrub(_as_text(value))[:MAX_REASON_CHARS]


# ── module-level helpers ─────────────────────────────────────────────────────


def _describe(exc: BaseException) -> str:
    """The ONE exception renderer: a class name, never a message."""
    return safe_reason.describe_exception(exc)


def _is_timeout(exc: BaseException) -> bool:
    """A socket or urllib timeout, however it is wrapped."""
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    return isinstance(reason, TimeoutError)


def _spawn_daemon_thread(job: Callable[[], None]) -> object:
    """The default ``probe_spawn``: one daemon thread per probe."""
    thread = threading.Thread(target=job, name="embodiment-voice-probe", daemon=True)
    thread.start()
    return thread


def _finite_or_none(value: object) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _elapsed_ms(start: Optional[float], end: Optional[float]) -> Optional[float]:
    """Milliseconds between two monotonic readings, or ``None`` if either is absent.

    Negative is impossible from a monotonic clock and is reported as ``None``
    rather than as a small number: it would mean the two readings did not come
    from the same clock, and publishing a plausible-looking figure from that
    is worse than publishing nothing.
    """
    if start is None or end is None:
        return None
    delta = (end - start) * 1000.0
    return round(delta, 3) if delta >= 0 else None
