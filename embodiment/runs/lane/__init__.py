"""The runs lane: Gwen's runs in the culture-agents core, submitted, stopped and followed
(D5 t15; claims c7, c22, c56, c75; obligation o2).

What it does, and in what order:

- **Submit** (:meth:`RunsLane.submit`, called by the ``start_run`` tool on the turn
  thread). The idempotency key is written to the run book with the request
  (:meth:`~embodiment.runs.book.RunBook.plan`) before anything is sent; then the cited
  client's ``submit`` runs on a thread of its own and the turn waits at most
  :data:`SUBMIT_DEADLINE_S`. In time, the run id is kept with its token
  (``record_submitted``), the token joins the daemon's scrub set before anything else
  sees it, and the tool returns one sentence. Otherwise the tool returns a refusal code
  as a value and one degradation is recorded; the turn is never parked and nothing
  raises into it.
- **A submit the core may have taken is never abandoned.** When the answer was lost
  after the request was sent (``CoreUnavailable`` from the keyed attempts, an answer
  that is not the contract's shape, the core's own ``unavailable``), the plan is kept
  with its key and request, the key (not a secret) is in the degradation, and the
  lane's resend sends the same key again: the core replays the run it took, or takes it
  now. The turn hears ``run-refused-unconfirmed``: the run is not confirmed and may still
  start. A plan is abandoned only when nothing was sent (the core never answered the
  version check) or the core refused it (``denied``, ``invalid`` ...).
- **Past the deadline** the turn gets ``run-refused-timeout`` and one degradation, and
  the submit finishes on its own thread: a late answer keeps the run (it exists on the
  core, so it can be stopped and its end arrives), a lost one keeps the plan as above.
  "Stop" said meanwhile is remembered for that key and sent when the run arrives (in
  memory: a restart forgets it).
- **Follow** (:meth:`RunsLane.start`, a thread of its own, off the turn thread). Each
  round resends the plans no turn is sending, then :class:`~embodiment.runs.follow.
  RunReader` reads every unfinished run (one run's failure is that run's alone). A core
  that does not answer is one degradation per outage and a pause of
  :data:`CORE_RETRY_S`, never a crash and never a busy loop; any other fault is recorded
  once per outage and paused the same way.

The run token never reaches a log, an event, a status field, a prompt or the model: it
is read from the book only to cancel, and every degradation reason here is built from
codes, keys and run ids alone.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from embodiment.runs import follow as follow_module
from embodiment.runs.client import (  # noqa: F401  # re-exported: the lane's client errors
    BadAnswer,
    ClientError,
    ControlClient,
    CoreRefused,
    CoreUnavailable,
)
from embodiment.runs.config import RunsConfig
from embodiment.runs.follow import (  # noqa: F401  # re-exported: the lane's codes
    DEGRADED_ARRIVAL,
    DEGRADED_EVENT_GAP,
    DEGRADED_RUN_GONE,
    DEGRADED_RUN_UNREADABLE,
    MAX_RUN_PAUSE_S,
    RUN_RETRY_S,
    code_of,
)
from embodiment.runs.gate import RunGate
from embodiment.runs.lane.common import (  # noqa: F401  # re-exported: the moved names
    _CORE_BUSY,
    _COUNTERS,
    _NO_ANSWER,
    ABANDONED,
    ARRIVAL_EVENT,
    CALLER_REF_SCHEME,
    CANCEL_PENDING,
    CANCEL_REFUSALS,
    CANCEL_SENT,
    CANCELS,
    CORE_RETRY_S,
    DEGRADED_BOOK,
    DEGRADED_CALL_FAULT,
    DEGRADED_CANCEL,
    DEGRADED_CORE_DOWN,
    DEGRADED_GUARDED,
    DEGRADED_LANE_FAULT,
    DEGRADED_RESEND_REFUSED,
    DEGRADED_SUBMIT_REFUSED,
    DEGRADED_SUBMIT_TIMEOUT,
    DEGRADED_SUBMIT_UNAVAILABLE,
    DEGRADED_SUBMIT_UNCONFIRMED,
    DEGRADED_TOOL_REFUSED,
    HARNESS,
    KEPT,
    LANE_POLL_S,
    READ_TIMEOUT_S,
    REFUSE_BOOK,
    REFUSE_CORE,
    REFUSE_NO_RUN,
    REFUSE_TIMEOUT,
    REFUSE_UNAVAILABLE,
    REFUSE_UNCONFIRMED,
    REPO,
    REQUEST_FIELDS,
    RUN_EVENT,
    STARTED,
    SUBMIT_DEADLINE_S,
    SUBMIT_REFUSALS,
    SUBMIT_TIMEOUT_S,
    TASK,
    TURN,
    TURN_SENT,
    TURN_STARTED,
    UNCONFIRMED,
    CoreCall,
    _answer_in,
    _ignore,
    _Pending,
    maybe_taken,
    off_status,
)
from embodiment.runs.lane.loop import (  # noqa: F401  # re-exported: the moved names
    _LaneLoop,
)
from embodiment.runs.lane.stop import (  # noqa: F401  # re-exported: the moved names
    _LaneStop,
)
from embodiment.runs.lane.submit import (  # noqa: F401  # re-exported: the moved names
    _LaneSubmit,
)


class RunsLane(_LaneSubmit, _LaneStop, _LaneLoop):
    """Gwen's runs: the submit and stop the tools call, and the thread that follows them."""

    def __init__(
        self,
        config: RunsConfig,
        book: Any,
        arrivals: Any,
        *,
        client_factory: Optional[Callable[[float], Any]] = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        submit_deadline: float = SUBMIT_DEADLINE_S,
        poll_s: float = LANE_POLL_S,
        retry_s: float = CORE_RETRY_S,
        gate: Optional[RunGate] = None,
    ) -> None:
        self.config = config
        self.book = book
        self.arrivals = arrivals
        self._factory = client_factory or self._client
        self._clock = clock
        self._monotonic = monotonic
        self._submit_deadline = float(submit_deadline)
        self._poll_s = float(poll_s)
        self._retry_s = float(retry_s)
        self._reader = self._factory(READ_TIMEOUT_S)
        self._sender = self._factory(SUBMIT_TIMEOUT_S)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._inflight: set[str] = set()
        self._stop_wanted: set[str] = set()
        self._resend_after: dict[str, float] = {}
        self._faults: set[str] = set()
        self._core = "unknown"
        self._counts = dict.fromkeys(_COUNTERS, 0)
        self._last_error: Optional[str] = None
        self._last_submit_s: Optional[float] = None
        self._tool_calls = self._tool_started = self._tool_sent = 0
        #: Refused run tool calls by code (every refusal, wherever it was made).
        self._tool_refusals: dict[str, int] = {}
        #: The last run tool outcome on each thread: a refusal's code, or ``None``.
        self._here = threading.local()
        self.bind()
        #: The run-control gate (a decision model); without one every call fails closed.
        self.gate = gate if gate is not None else RunGate(None)
        self.gate.bind(lambda code, reason: self._record(code, reason))
        self._reading = follow_module.RunReader(
            book,
            arrivals,
            self._reader,
            follow_module.ReaderHooks(
                record=lambda code, reason: self._record(code, reason),
                run_event=self._run_event,
                publish=lambda kind, data: self._publish(kind, data),
                count=self._count,
                clock=clock,
                monotonic=monotonic,
                stopping=self._stop.is_set,
            ),
        )

    def _client(self, timeout: float) -> ControlClient:
        caller = {"kind": "agent", "id": self.config.agent_id}
        return ControlClient(caller, path=self.config.socket, timeout=timeout)

    def bind(
        self,
        *,
        publish: Callable[[str, dict[str, Any]], None] = _ignore,
        record: Callable[..., None] = _ignore,
        add_secret: Callable[[str], None] = _ignore,
        log: Callable[..., None] = _ignore,
    ) -> None:
        """The daemon's hooks: publish a bus event, record a degradation (``code``,
        ``reason``, ``once``), add a secret to every scrub set, write a log line."""
        self._publish, self._record_hook = publish, record
        self._add_secret, self._log = add_secret, log

    # -- small shared parts ------------------------------------------------------------
    def _count(self, name: str, error: Optional[str] = None) -> int:
        with self._lock:
            self._counts[name] += 1
            if error is not None:
                self._last_error = error
            return self._counts[name]

    def _record(self, code: str, reason: str) -> None:
        self._here.recorded = True  # a refused tool call already has its line
        self._record_hook(code, reason, once=False)

    def refused(self, code: str) -> str:
        """A refusal the tool returns before anything is sent (bad task, not allowed)."""
        self._count("refusals", code)
        return f"{code}: nothing was started. Say so in one short sentence."

    def guarded(self, tool: str, code: str) -> str:
        """A tool call the turn may not make (c12): counted, recorded, refused."""
        number = self._count("guarded", code)
        self._record(
            DEGRADED_GUARDED, f"{tool}: {code}: not on the operator's own words (#{number})"
        )
        return f"{code}: only the user's own words in this turn can start or stop a run."

    def _run_event(self, run_id: str, state: str, conversation_id: str) -> None:
        self._publish(
            RUN_EVENT,
            {
                "run_id": run_id,
                "state": state,
                "at": self._clock(),
                "conversation_id": conversation_id,
            },
        )
