"""embodiment.daemon.app.config, split out of :mod:`embodiment.daemon.app`.

The daemon app's configuration and its records: :class:`AppConfig`, a turn's timing,
the ears session, an ear handover and the close report.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field, replace
from typing import Any, Optional

from embodiment import memory as memory_module
from embodiment.daemon import arrival_voice as arrival_voice_module
from embodiment.daemon.app.codes import _elapsed_ms
from embodiment.daemon.app.names import (
    ACCESS_MODE_OFF,
    DEFAULT_SPEAKER_ROLE,
    RECALL_MODE_SEMANTIC,
    close_budget_for,
)
from embodiment.daemon.lifecycle import DEFAULT_SHUTDOWN_DEADLINE
from embodiment.http import server as server_module
from embodiment.realtime import wire
from embodiment.turn import SYSTEM_PROMPT


@dataclass(frozen=True)
class AppConfig:
    """Everything the daemon runs under. No secret is ever logged from here."""

    gateway_url: str = "http://localhost:8001"
    api_key: str = field(default="", repr=False)
    language: str = wire.LANGUAGE
    #: ``True``: a second ear displaces the first. ``False``: it is refused.
    preempt_ear: bool = True
    #: The bound on one background recall (voice and typed). ``None``, the
    #: default, DERIVES it per recall from the store the last semantic recall
    #: scored (:func:`derive_recall_deadline`, t23). A number pins it — tests,
    #: or an operator overriding the derivation. How long a spoken turn WAITS
    #: for memory is a different clock: the head start,
    #: ``RecallEventsConfig.head_start_s`` (0.25 s).
    recall_deadline: Optional[float] = None
    recall_top_k: int = 5
    #: :data:`RECALL_MODE_SEMANTIC` (the shipped mode) or
    #: :data:`RECALL_MODE_KEYWORD` (the one-flag rollback). The mode actually
    #: in effect — a semantic request the store demoted — is what
    #: ``status()["recall"]["mode"]`` reports, never this value.
    recall_mode: str = RECALL_MODE_SEMANTIC
    #: The minimum cosine similarity semantic recall returns (c52). Passed to
    #: :class:`~embodiment.memory.RoomMemory` by :func:`main`. **Provisionally
    #: calibrated** by t18 (0.715; ``memory.SIMILARITY_THRESHOLD_CALIBRATED`` stays
    #: False — small n, in-sample; see :data:`RECALL_RESULTS_DOC`).
    similarity_threshold: float = memory_module.DEFAULT_SIMILARITY_THRESHOLD
    #: The memory follow-up gates (t13, c60). Both ``None`` = follow-ups OFF:
    #: every late recall is dropped and counted. They are derived later from
    #: the measured recall-arrival distribution (t18), never guessed here —
    #: CLAUDE.md lesson 1. The threshold is in similarity units, so a keyword
    #: recall (no score) never clears it.
    follow_up_window_s: Optional[float] = None
    follow_up_threshold: Optional[float] = None
    #: ``off`` / ``on`` / ``incomplete`` — what :func:`main` found in the Access
    #: env. Reported in status; it decides nothing here (the guard does).
    access_mode: str = ACCESS_MODE_OFF
    #: The speech-to-speech role NAME, or ``None``. Reported for the chat
    #: page's button only; nothing in this daemon calls it.
    s2s_role: Optional[str] = None
    #: How often :meth:`DaemonApp.run` pumps the bus clock and the out-features.
    poll_interval_s: float = 0.5
    #: The whole-app shutdown bound. Derived from lifecycle's watchdog, never
    #: chosen beside it: :func:`main` reads the runner's value from
    #: :data:`~embodiment.daemon.lifecycle.ENV_SHUTDOWN_DEADLINE` and the
    #: default here is the same derivation from the runner's default.
    shutdown_deadline: float = close_budget_for(DEFAULT_SHUTDOWN_DEADLINE)
    #: Utterances that may wait for the turn thread before one is dropped.
    turn_queue_size: int = 8
    #: The model seam's own bound, in seconds.
    completion_deadline: float = 60.0
    #: The role the speaker resolves by NAME on the gateway (never by model);
    #: :data:`ENV_SPEAKER_ROLE` sets it.
    role: str = DEFAULT_SPEAKER_ROLE
    #: Whether :data:`ENV_SPEAKER_ROLE` was unset or a role name (status shows it).
    role_valid: bool = True
    system_prompt: str = SYSTEM_PROMPT
    memory_scope: str = "gwen"
    added_by: str = "gwen"
    session_summary_deadline: float = 5.0
    #: Open the room ear in :meth:`DaemonApp.start`. ``False``, the default:
    #: live voice is opt-in from the page's Live button (d6), so the daemon
    #: comes up deaf, says so (``mic`` event, ``ear: None``), and serves text.
    listen_on_start: bool = False
    #: Whether a browser/robot ear (:class:`~embodiment.audio.remote.RemoteEndpoint`)
    #: is started by the daemon. False by default; ``status()`` reads it True
    #: when :attr:`device_voice` is on (d8), whose relay starts that ear. The
    #: field exists so the dashboard has a stable contract to read (t18).
    realtime_ear_enabled: bool = False
    #: The URL such an ear would be reached on. ``None`` by default; with
    #: :attr:`device_voice` on, ``status()`` names the same-origin ``/api/ear``.
    #: Never carries a secret: a credential never goes in a URL
    #: (``embodiment.audio.remote``'s own rule).
    realtime_ws_url: Optional[str] = None
    #: Bind the memory tools — ``remember`` (``d7``) and ``forget`` (``d8``) —
    #: into the turn. On by default: the operator's decision is that
    #: remembering and forgetting are the MODEL's to call, not phrases the
    #: daemon pattern-matches. One flag for both: a Gwen who can remember but
    #: not forget is the live failure this replaced.
    remember_tool: bool = True
    #: Turns the daemon starts for an arrival (D5 t17, c46): OFF unless
    #: ``EMBODIMENT_PROACTIVE_TURNS=on`` (the owner's decision, 2026-12-15). Arrivals are
    #: still stored and still enter the operator's next completion either way.
    proactive_turns: bool = False
    #: Whether the setting above was unset or a word it knows (status shows it).
    proactive_turns_valid: bool = True
    #: The event inlet (owner decision, 2026-12-16): off unless ``EMBODIMENT_EVENT_INLET=on``.
    #: With it off a start reads and writes no credential file and the guard refuses every
    #: caller of the inlet.
    event_inlet: bool = False
    #: Whether the setting above was unset or a word it knows (status shows it).
    event_inlet_valid: bool = True
    #: The context strip (D5 t23): off unless ``EMBODIMENT_CONTEXT_STRIP=on``. Off, the points
    #: route answers ``off`` and no context is chunked or embedded; the page draws no strip.
    context_strip: bool = False
    #: Whether the setting above was unset or a word it knows (status shows it).
    context_strip_valid: bool = True
    #: Which arrival levels are heard (D5 t19, c44): ``off`` (none, the default),
    #: ``normal`` (normal and urgent) or ``urgent``; ``EMBODIMENT_SPEECH_LEVEL`` sets it.
    #: Quiet is never heard.
    speech_level: str = arrival_voice_module.DEFAULT_SPEECH_LEVEL
    #: Web push (D5 t24): OFF unless ``EMBODIMENT_WEB_PUSH=on`` AND a public hostname is set
    #: (owner decision, 2026-12-15). The public hostname alone does not arm it.
    web_push: bool = False
    #: Whether ``EMBODIMENT_WEB_PUSH`` was unset or a word it knows (status shows it).
    web_push_valid: bool = True
    #: The run-claim check (D5, ``runs/claims.py``): a reply of an operator's turn that
    #: claims a run action no run tool performed gets a fixed correction after it. OFF
    #: unless ``EMBODIMENT_RUN_CLAIM_CHECK=on`` (the owner's rule: off until turned on).
    run_claim_check: bool = False
    #: Whether the setting above was unset or a word it knows (status shows it).
    run_claim_check_valid: bool = True
    #: Device voice (owner decision d8): OFF unless ``EMBODIMENT_DEVICE_VOICE=on``. On, the
    #: dashboard serves ``GET /api/ear`` and a page off loopback uses its own device's mic
    #: and speaker as the ear (:mod:`embodiment.daemon.device_voice`).
    device_voice: bool = False
    #: Whether the setting above was unset or a word it knows (status shows it).
    device_voice_valid: bool = True
    #: The barge-in decider (owner, 2026-12-21): OFF unless ``EMBODIMENT_BARGE_DECIDER=on``.
    #: On, an onset while Gwen speaks through an endpoint that can pause pauses her and the
    #: gateway's decider rules on its transcript (:mod:`embodiment.daemon.barge_decider`).
    barge_decider: bool = False
    #: Whether the setting above was unset or a word it knows (status shows it).
    barge_decider_valid: bool = True
    #: Spoken stream: OFF unless ``EMBODIMENT_SPOKEN_STREAM=on``; spoken thinking: sent as
    #: before unless ``EMBODIMENT_SPOKEN_THINKING=off`` (:mod:`embodiment.daemon.spoken_stream`).
    spoken_stream: bool = False
    spoken_stream_valid: bool = True
    spoken_thinking_off: bool = False
    spoken_thinking_valid: bool = True
    #: Spoken fillers and the think tool: each OFF unless set ``on``
    #: (:mod:`embodiment.daemon.spoken_fillers`).
    spoken_fillers: bool = False
    spoken_fillers_valid: bool = True
    spoken_think_tool: bool = False
    spoken_think_tool_valid: bool = True
    http_enabled: bool = True
    bind: str = "127.0.0.1"
    port: int = server_module.DEFAULT_PORT
    #: Required for ANY routable bind — t16's rule, enforced at the CLI's
    #: parse time and again here. Binding off loopback puts the dashboard,
    #: the event stream (which carries the transcript) and the control API on
    #: the network, with the install secret and the Host/Origin allow-list as
    #: the only things in front of them.
    bind_public: bool = False
    #: Extra hosts the guard accepts, beyond loopback — a tailnet address or
    #: name, for instance. Each is also accepted as an ``http://<host>``
    #: Origin, so the dashboard's own fetches pass the Origin check.
    allowed_hosts: tuple[str, ...] = ()
    #: The public hostname, when the dashboard sits behind a Cloudflare
    #: tunnel. ``None`` means no Host is public. Its Origin (both schemes) is
    #: allow-listed so the dashboard's own POSTs reach the assertion check
    #: and meet the DOCUMENTED refusal rather than ``http-refused-origin``.
    public_hostname: Optional[str] = None


@dataclass(frozen=True)
class TurnTiming:
    """When each stage of one turn happened. Numbers and ids; never text.

    t21 measures "end-of-speech to first reply audio", so the stages are
    recorded where they actually occur rather than reconstructed afterwards:
    ``eos_at`` on the ears' ``speech_stopped``, ``transcript_at`` on the
    transcription, ``reply_text_at`` when senses returned, ``first_audio_at``
    at the voice's first successful ``endpoint.play()``, ``spoken_done_at``
    when the reply was fully queued.

    **``spoken_done_at`` is when the audio was QUEUED, not heard.** Nothing in
    this process can observe a listener; naming it anything else would be the
    kind of claim this package exists to refuse.

    The ``*_at`` values are ``time.monotonic()`` and are therefore comparable
    only within one process run — which is why the derived milliseconds are
    computed here, beside the values they come from, and why ``eos_wall``
    carries a wall clock for anyone correlating with another machine's log.
    ``eos_at_ms`` is lobes' OWN offset from the ``speech_stopped`` event, kept
    unaltered so a disagreement between its clock and ours stays visible
    instead of being averaged away.

    ``None`` anywhere means that stage did not happen — a superseded turn
    never reaches audio, a failed one never reaches a reply — and is a
    different fact from zero.
    """

    serial: int
    eos_at: Optional[float] = None
    eos_wall: Optional[float] = None
    eos_at_ms: Optional[int] = None
    transcript_at: Optional[float] = None
    reply_text_at: Optional[float] = None
    first_audio_at: Optional[float] = None
    spoken_done_at: Optional[float] = None
    eos_to_first_audio_ms: Optional[float] = None
    transcript_to_first_audio_ms: Optional[float] = None
    superseded: bool = False
    failed: bool = False
    rendered_ids: tuple[str, ...] = ()
    #: ``EMBODIMENT_SPOKEN_STREAM=on`` only (in :meth:`to_dict` only then): numbers and
    #: flags from :meth:`DaemonApp._spoken_timing` (when the first sentence existed, when its
    #: synthesis started and returned, the pieces, whether what was spoken differed from the
    #: checked text), as ``(key, value)`` pairs.
    spoken_stream: bool = False
    stream_fields: tuple[tuple[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        extra = {"spoken_stream": True, **dict(self.stream_fields)} if self.spoken_stream else {}
        return {**self._base_dict(), **extra}

    def _base_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "eos_at": self.eos_at,
            "eos_wall": self.eos_wall,
            "eos_at_ms": self.eos_at_ms,
            "transcript_at": self.transcript_at,
            "reply_text_at": self.reply_text_at,
            "first_audio_at": self.first_audio_at,
            "spoken_done_at": self.spoken_done_at,
            "eos_to_first_audio_ms": self.eos_to_first_audio_ms,
            "transcript_to_first_audio_ms": self.transcript_to_first_audio_ms,
            "superseded": self.superseded,
            "failed": self.failed,
            "rendered_ids": list(self.rendered_ids),
        }

    def derived(self) -> "TurnTiming":
        """The same record with the millisecond figures filled in."""
        return replace(
            self,
            eos_to_first_audio_ms=_elapsed_ms(self.eos_at, self.first_audio_at),
            transcript_to_first_audio_ms=_elapsed_ms(self.transcript_at, self.first_audio_at),
        )


@dataclass(frozen=True)
class _Heard:
    """One utterance on its way to a turn, with when its stages happened."""

    text: str
    eos_at: Optional[float] = None
    eos_wall: Optional[float] = None
    eos_at_ms: Optional[int] = None
    transcript_at: Optional[float] = None
    #: The kept recording of this utterance (d11), and its typed times (d12).
    recording: Optional[dict] = None
    witnessed: Optional[float] = None
    transcribed: Optional[float] = None


#: Onsets and kept utterances waiting for their stop or transcript, by item id.
_UTTERANCES_HELD = 16


@dataclass(eq=False)
class _EarsSession:
    """One dialled realtime session and everything the thread serving it owns.

    Captured at start and carried by the thread, so a thread that outlives
    a redial closes the client and the loop IT was given — never
    ``self._ears`` or ``self._ears_loop``, which by then name the NEW
    session (review finding 7: the old listener's ``finally`` closed the new
    client and cleared the new loop). ``closed`` and ``close_done`` are per
    session for the same reason: the app-level events were ``clear()``-ed by
    the new session, which re-armed the old thread's close.
    """

    client: Any
    rate: int
    closed: threading.Event = field(default_factory=threading.Event)
    close_done: threading.Event = field(default_factory=threading.Event)
    loop: Optional[asyncio.AbstractEventLoop] = None
    thread: Optional[threading.Thread] = None


@dataclass(frozen=True)
class EarHandover:
    """What one :meth:`DaemonApp.attach_ear` / :meth:`detach_ear` did."""

    ear: str
    attached: bool
    refused: bool = False
    preempted: bool = False
    previous: Optional[str] = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ear": self.ear,
            "attached": self.attached,
            "refused": self.refused,
            "preempted": self.preempted,
            "previous": self.previous,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AppCloseReport:
    """What :meth:`DaemonApp.close` finished, and what it did not."""

    closed: bool
    already_closed: bool = False
    ears_stopped: bool = True
    turn_thread_stopped: bool = True
    turns_abandoned: int = 0
    voice_closed: bool = True
    endpoint_closed: bool = True
    server_stopped: bool = True
    session_closed: bool = True
    memory_closed: bool = True
    bus_closed: bool = True
    drain_stopped: bool = True
    backfill_stopped: bool = True
    library_stopped: bool = True
    mesh_stopped: bool = True
    runs_stopped: bool = True
    elapsed_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "closed": self.closed,
            "already_closed": self.already_closed,
            "ears_stopped": self.ears_stopped,
            "turn_thread_stopped": self.turn_thread_stopped,
            "turns_abandoned": self.turns_abandoned,
            "voice_closed": self.voice_closed,
            "endpoint_closed": self.endpoint_closed,
            "server_stopped": self.server_stopped,
            "session_closed": self.session_closed,
            "memory_closed": self.memory_closed,
            "bus_closed": self.bus_closed,
            "drain_stopped": self.drain_stopped,
            "backfill_stopped": self.backfill_stopped,
            "library_stopped": self.library_stopped,
            "mesh_stopped": self.mesh_stopped,
            "runs_stopped": self.runs_stopped,
            "elapsed_s": round(self.elapsed_s, 3),
        }

    @property
    def unfinished(self) -> tuple[str, ...]:
        """Every part that did not finish inside the deadline."""
        pairs = (
            ("ears", self.ears_stopped),
            ("turn_thread", self.turn_thread_stopped),
            ("voice", self.voice_closed),
            ("endpoint", self.endpoint_closed),
            ("server", self.server_stopped),
            ("session", self.session_closed),
            ("drain", self.drain_stopped),
            ("backfill", self.backfill_stopped),
            ("library", self.library_stopped),
            ("mesh", self.mesh_stopped),
            ("runs", self.runs_stopped),
            ("memory", self.memory_closed),
            ("bus", self.bus_closed),
        )
        return tuple(name for name, done in pairs if not done)
