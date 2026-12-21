"""embodiment.daemon.app.dx.init — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

Construction. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Iterable, Optional

from embodiment import silence as silence_module
from embodiment.audio.features import FeatureExtractor
from embodiment.daemon import device_voice as device_voice_module
from embodiment.daemon import spoken_fillers as spoken_fillers_module
from embodiment.daemon.app.codes import RECENT_TURNS
from embodiment.daemon.app.config import AppCloseReport, AppConfig, _EarsSession, _Heard
from embodiment.daemon.app.lanes import AppFactories, AppLanes
from embodiment.daemon.app.prompts import (
    FORGET_FACT_DESCRIPTION,
    FORGET_ID_DESCRIPTION,
    FORGET_TOOL_DESCRIPTION,
    FORGET_TOOL_NAME,
    REMEMBER_FACT_DESCRIPTION,
    REMEMBER_TOOL_DESCRIPTION,
    REMEMBER_TOOL_NAME,
    _now_local,
)
from embodiment.daemon.app.turn_helpers import _as_seam
from embodiment.daemon.state import DaemonState
from embodiment.http import server as server_module
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry, bind_tools


class _InitMixin:
    """DaemonApp: construction."""

    def __init__(
        self,
        *,
        state: DaemonState,
        bus: Any,
        memory: Any,
        complete: Callable[..., Any],
        factories: AppFactories,
        config: Optional[AppConfig] = None,
        summarise: Optional[Callable[..., Any]] = None,
        redact: Iterable[str] = (),
        server: Any = None,
        tools: Optional[ToolRegistry] = None,
        clock: Callable[[], float] = time.monotonic,
        now: Optional[Callable[[], datetime]] = None,
        lanes: Optional[AppLanes] = None,
    ) -> None:
        self._config = config or AppConfig()
        self._state = state
        self._bus = bus
        self._memory = memory
        self._tools = tools if tools is not None else ToolRegistry()
        if self._config.remember_tool and REMEMBER_TOOL_NAME not in self._tools.specs:
            # Registered BEFORE the seam is bound below, so the schema reaches
            # the wire: bind_tools closes over the registry as it is, and
            # turn.turn records a registry whose tools the model was never
            # shown. The registry is otherwise empty by default, which is the
            # package's own rule — this daemon binds two tools over Gwen's own
            # private memory, and stay_silent (below).
            self._tools.register(
                REMEMBER_TOOL_NAME,
                {
                    "type": "object",
                    "properties": {
                        "fact": {"type": "string", "description": REMEMBER_FACT_DESCRIPTION}
                    },
                    "required": ["fact"],
                },
                self._remember_tool,
                description=REMEMBER_TOOL_DESCRIPTION,
            )
        if self._config.remember_tool and FORGET_TOOL_NAME not in self._tools.specs:
            self._tools.register(
                FORGET_TOOL_NAME,
                {
                    "type": "object",
                    "properties": {
                        "record_id": {"type": "string", "description": FORGET_ID_DESCRIPTION},
                        "fact": {"type": "string", "description": FORGET_FACT_DESCRIPTION},
                    },
                    # Neither is required on its own (d10): an id when one was
                    # recalled, the fact's own words when none was.
                    "required": [],
                },
                self._forget_tool,
                description=FORGET_TOOL_DESCRIPTION,
            )
        # Every turn is offered chosen silence (issue 90): every completion's registry
        # starts from this one (``_turn_tools`` copies it), whatever path started it.
        silence_module.register_stay_silent(self._tools)
        self._silences = silence_module.SilenceCount()
        prebound = getattr(complete, BOUND_REGISTRY_ATTR, None) is self._tools
        #: The schema-aware seam, kept so a typed turn can bind its OWN registry
        #: (memory tools + that turn's library tools, t13). ``None`` when the
        #: caller handed a callable already bound: its tools cannot be widened.
        self._seam: Optional[Callable[..., Any]] = None if prebound else _as_seam(complete)
        self._complete = complete if prebound else bind_tools(self._seam, self._tools)
        self._ears_factory = factories.ears
        self._ears: Any = None
        self._ears_rate: Optional[int] = None
        self._ears_sessions = 0
        self._ears_redials = 0
        self._endpoint_factory = factories.endpoint
        self._voice_factory = factories.voice or (lambda endpoint: None)
        self._session_factory = factories.session
        self._summarise = summarise
        #: Every literal spelling of every secret this daemon holds, in the
        #: forms they can arrive in. Built once: the scrub runs on every
        #: reply, and recomputing the escaped forms per turn would be work
        #: done on the hot path for a value that never changes.
        self._secret_forms = server_module.redaction_forms(
            tuple(s for s in (self._config.api_key, *redact) if s)
        )
        self._server = server
        self._clock = clock
        self._now = now or _now_local

        self._lock = threading.RLock()
        self._ear_lock = threading.RLock()
        self._ear_name: Optional[str] = None
        self._ear_endpoint: Any = None
        self._voice: Any = None
        self._generation = 0
        self._handovers = 0
        #: The device ear's lease and counters (d8); unused while the lane is off.
        self._device_ear = device_voice_module.DeviceEarCounters(
            self._config.device_voice, self._config.device_voice_valid
        )
        self._refusals = 0
        #: The spoken stream's counts (0.30.0): turns it spoke, turns whose spoken text
        #: differed from the checked reply, sentences dropped on a barge-in.
        self._spoken_lock = threading.Lock()
        self._spoken_counts = {"streamed_turns": 0, "differed": 0, "dropped_on_barge_in": 0}
        self._fillers = spoken_fillers_module.FillerCounts()  # fillers and the think tool
        self._frames_dropped_no_session = 0
        self._pending_eos: Optional[tuple[float, float, Optional[int]]] = None
        self._recent_turns: deque[dict[str, Any]] = deque(maxlen=RECENT_TURNS)
        self._replies_scrubbed = 0
        self._teardown_timeouts = 0
        self._unreaped_endpoints: list[Any] = []
        self._barge_in_stop_timeouts = 0
        self._mute_intent = False
        self._warmups = 0
        self._warmup_failures = 0
        self._stale_frames = 0
        self._stale_generation: Optional[int] = None
        self._stale_generation_frames = 0
        self._stale_generation_recorded = False
        self._frames_captured = 0
        self._frames_forwarded = 0
        self._frames_refused = 0
        self._features_in = FeatureExtractor()

        self._clients = 0
        self._remote_clients = 0

        self._transcripts_received = 0
        self._empty_commits = 0
        self._transcripts_not_text = 0
        self._turns_completed = 0
        self._turns_in_flight = 0
        self._turn_serial = 0
        self._superseded_serial = -1
        self._turns_superseded = 0
        self._turns_dropped = 0
        self._turns_failed = 0
        self._remember_tool_calls = 0
        self._remember_tool_written = 0
        self._remember_tool_refused = 0
        self._forget_tool_calls = 0
        self._forget_tool_written = 0
        self._forget_tool_refused = 0
        self._tool_replies_answered = 0
        self._asks_detected = 0
        self._asks_remembered = 0
        self._asks_failed = 0
        self._asks_deferred = 0
        self._asks_missed = 0
        self._summary_attempted = 0
        self._summary_written = 0
        self._summary_skip_reason: Optional[str] = None
        self._recall_mode: Optional[str] = None
        self._recall_last_hits = 0
        self._recall_hits_total = 0
        self._recall_rendered_total = 0
        self._recall_empty_total = 0
        self._recall_deadline_exceeded = 0
        self._recall_errors = 0
        self._recall_fallback_hits = 0
        self._recall_archived_hidden = 0
        self._recall_last_ids: tuple[str, ...] = ()
        self._recall_calls = 0
        #: The active records the last semantic recall scored (t23), or None
        #: when unknown: never observed, or forgotten after a missed deadline.
        self._active_records: Optional[int] = None
        self._store_level = 0
        self._degradation_counts: dict[str, int] = {}
        self._publish_errors = 0
        self._ledger_errors = 0

        self._session: Any = None
        self._voice_folded = 0
        self._session_folded = 0

        self._started = False
        self._closed = False
        self._stopping = False
        self._close_report: Optional[AppCloseReport] = None

        self._turn_queue: "queue.Queue[_Heard]" = queue.Queue(
            maxsize=max(1, int(self._config.turn_queue_size))
        )
        self._turn_thread: Optional[threading.Thread] = None
        self._ears_thread: Optional[threading.Thread] = None
        self._ears_loop: Optional[asyncio.AbstractEventLoop] = None
        self._ears_session: Optional[_EarsSession] = None
        self._ears_connected = False
        self._ears_close_bound: Optional[float] = None
        self._worker_stop = threading.Event()
        self._init_lanes(lanes or AppLanes())
