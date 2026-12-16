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
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.runs import book as book_module
from embodiment.runs import follow as follow_module
from embodiment.runs.client import (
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
from embodiment.runs.naming import run_token
from embodiment.runs.replies import ACTED_SENT, ACTED_STARTED
from embodiment.runs.tool import TurnRef

#: How long the submit and the stop calls to the core may take (c56, h43, obligation o2).
#: The decision before them has its own deadline (2.5 s), so a tool call can take about
#: 4.5 s in all: o2's 2 s holds for the call to the core, not the whole tool (a deviation
#: the owner was asked to approve).
SUBMIT_DEADLINE_S = 2.0
#: The pause between two rounds of reading the unfinished runs.
LANE_POLL_S = 1.0
#: The pause after the core did not answer the lane, before it is asked again.
CORE_RETRY_S = 5.0
#: Seconds one read of the lane may take (the core is on this machine).
READ_TIMEOUT_S = 1.0
#: Seconds one submit or cancel request may take on its own thread. Longer than the turn's
#: deadline on purpose: a request cut short is retried with the same key and the core then
#: replays it without the token, which only the first answer carries.
SUBMIT_TIMEOUT_S = 10.0

#: The caller reference's scheme and value names (docs/d5/callers.md in culture-agents).
CALLER_REF_SCHEME = "embodiment"

#: Tool results. A start is one sentence the model can say; every refusal names its code.
STARTED = "run-started"
CANCEL_SENT = "run-cancel-sent"
CANCEL_PENDING = "run-cancel-pending"
REFUSE_TIMEOUT = "run-refused-timeout"
REFUSE_UNAVAILABLE = "run-refused-core-unavailable"
REFUSE_UNCONFIRMED = "run-refused-unconfirmed"
REFUSE_CORE = "run-refused-by-core"
REFUSE_BOOK = "run-refused-book"
REFUSE_NO_RUN = "run-refused-no-run"
#: What a run tool call did in a turn (:meth:`RunLane.turn_outcome`); the replies name them.
TURN_STARTED, TURN_SENT = ACTED_STARTED, ACTED_SENT

#: Degradation codes (source ``runs``).
DEGRADED_SUBMIT_UNAVAILABLE = "runs-submit-unavailable"
DEGRADED_SUBMIT_UNCONFIRMED = "runs-submit-unconfirmed"
DEGRADED_SUBMIT_REFUSED = "runs-submit-refused"
DEGRADED_SUBMIT_TIMEOUT = "runs-submit-timeout"
DEGRADED_BOOK = "runs-book-failed"
DEGRADED_GUARDED = "runs-guarded"
DEGRADED_CANCEL = "runs-cancel-failed"
DEGRADED_CORE_DOWN = "runs-lane-core-unavailable"
DEGRADED_RESEND_REFUSED = "runs-resend-refused"
DEGRADED_LANE_FAULT = "runs-lane-fault"
DEGRADED_CALL_FAULT = "runs-call-fault"
#: A run tool call that was refused (the tool and the code only).
DEGRADED_TOOL_REFUSED = "runs-tool-refused"

#: Bus kinds (``embodiment.bus``, both local only).
RUN_EVENT, ARRIVAL_EVENT = "run", "arrival"

#: The fields of a submit's request, kept in the run book while the run is planned.
TASK, REPO, HARNESS, TURN = "task", "repo", "harness", "turn"
REQUEST_FIELDS = (TASK, REPO, HARNESS)
#: Counters the tools move.
SUBMIT_REFUSALS, CANCEL_REFUSALS = "submit_refusals", "cancel_refusals"
CANCELS = "cancels"

#: What became of a submit: the run is kept, the plan is kept for a resend, or abandoned.
KEPT, UNCONFIRMED, ABANDONED = "kept", "unconfirmed", "abandoned"
#: The core's own word for "try again": the request may or may not have taken effect.
_CORE_BUSY = "unavailable"


#: What :func:`_answer_in` returns for a box its worker has not filled yet.
_NO_ANSWER = object()


def _answer_in(box: list[Any]) -> Any:
    """What a worker thread put in *box*, or :data:`_NO_ANSWER` when it has not answered."""
    return box[0] if box else _NO_ANSWER


def _ignore(*_args: Any, **_kwargs: Any) -> None:
    """The hook a lane uses until the daemon binds its own."""


def maybe_taken(exc: BaseException) -> bool:
    """Could the core have taken a submit that ended in *exc*? Then it is never abandoned.

    A ``CoreUnavailable`` that carries the key was raised after the keyed attempts (the
    request was sent at least once); one without it came from the version check, before
    anything was sent. An answer that is not the contract's shape, and the core's own
    ``unavailable``, say nothing of whether the run was taken."""
    if isinstance(exc, CoreUnavailable):
        return exc.idempotency_key is not None
    if isinstance(exc, CoreRefused):
        return exc.code == _CORE_BUSY
    return isinstance(exc, BadAnswer)


@dataclass(frozen=True)
class CoreCall:
    """What one bounded call to the core produced: its value, the error it raised (a
    client error, never a token), or that the deadline passed first."""

    value: Any = None
    error: Optional[BaseException] = None
    timed_out: bool = False
    #: The call raised something no client raises (a fault here, not the core's answer).
    fault: bool = False


@dataclass
class _Pending:
    """One submit on its own thread: its result, whether the caller stopped waiting, and
    what became of it once settled."""

    key: str
    result: Any = None
    done: bool = False
    gave_up: bool = False
    outcome: str = ""
    run_id: Optional[str] = None
    #: True for the lane's resend of a plan, False for a turn's own submit.
    resend: bool = False


class RunsLane:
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

    def _kept(self, key: str, submission: Any) -> Optional[str]:
        """The core answered a submit: keep the run and its token. The run id, or None."""
        run_id = submission.run.get("id") if isinstance(submission.run, dict) else None
        if not isinstance(run_id, str) or not run_id:
            self.book.abandon(key)
            return None
        token = submission.run_token
        if token:
            self._add_secret(token)  # before anything else could carry it (c75)
        saved = self.book.record_submitted(key, run_id, token)
        if not saved.ok:
            self._record(DEGRADED_BOOK, f"record_submitted: {saved.refusal} ({run_id})")
        run = self.book.by_key(key)
        self._run_event(run_id, "started", run.conversation_id if run else "")
        self._log("runs-submitted", run_id=run_id)
        with self._lock:
            wanted = key in self._stop_wanted
            self._stop_wanted.discard(key)
        if wanted and run is not None:
            self._stop_now(run)
        return run_id

    def _stop_now(self, run: Any) -> None:
        """A stop the operator said while this run's submit was pending (S4)."""
        box: list[Any] = []
        self._send_cancel(run, box)
        if box and not isinstance(box[0], BaseException):
            self._count(CANCELS)
            self._log("runs-cancel", run_id=run.run_id)
            return
        code = code_of(box[0]) if box and isinstance(box[0], CoreRefused) else _CORE_BUSY
        self._count(CANCEL_REFUSALS, REFUSE_CORE)
        self._record(DEGRADED_CANCEL, f"cancel {run.run_id} (said while pending): {code}")

    # -- submit: one path for the turn's send and the lane's resend ----------------------
    def _dispatch(
        self,
        pending: _Pending,
        request: dict[str, str],
        turn: TurnRef,
        deadline: Optional[float] = None,
    ) -> None:
        """Send the submit on its own thread; wait at most the deadline."""
        worker = threading.Thread(
            target=self._send, args=(pending, request, turn), name="embodiment-runs-submit"
        )
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._submit_deadline if deadline is None else deadline)
        with self._lock:
            pending.gave_up = not pending.done

    def _send(self, pending: _Pending, request: dict[str, str], turn: TurnRef) -> None:
        """The submit itself; settles here when the caller stopped waiting."""
        try:
            result: Any = self._submit_request(pending.key, request, turn)
        except (ClientError, ValueError, OSError) as exc:
            result = exc
        with self._lock:
            pending.result = result
            pending.done = True
            late = pending.gave_up
        if late:
            self._settle(pending)
            self._after_late(pending)

    def _settle(self, pending: _Pending) -> None:
        """Keep the run, keep the plan for a resend, or abandon it; the key leaves the
        set in flight either way."""
        result = pending.result
        if not isinstance(result, BaseException):
            pending.run_id = self._kept(pending.key, result)
            pending.outcome = KEPT if pending.run_id else ABANDONED
        elif maybe_taken(result) or (pending.resend and isinstance(result, CoreUnavailable)):
            pending.outcome = UNCONFIRMED  # a resend's core that is down keeps it too
        else:
            self.book.abandon(pending.key)
            pending.outcome = ABANDONED
        with self._lock:
            self._inflight.discard(pending.key)

    def _after_late(self, pending: _Pending) -> None:
        if pending.resend:
            self._resent(pending)
        elif pending.outcome == KEPT:
            self._count("late_submits")
        elif pending.outcome == UNCONFIRMED:
            self._unconfirmed(pending)

    def _unconfirmed(self, pending: _Pending) -> None:
        self._record(
            DEGRADED_SUBMIT_UNCONFIRMED,
            f"key {pending.key}: {type(pending.result).__name__}; kept for a resend",
        )

    def submit(
        self, task: str, repo: str, harness: str, turn: TurnRef, budget: Optional[float] = None
    ) -> str:
        """Submit a run within :data:`SUBMIT_DEADLINE_S`, or within *budget* when the gate
        already spent part of it; a sentence or a refusal code."""
        started = self._monotonic()
        key = f"gwen-{uuid.uuid4().hex}"
        with self._lock:
            self._inflight.add(key)
        request = {TASK: task, REPO: repo, HARNESS: harness, TURN: turn.turn_id}
        planned = self.book.plan(turn.conversation_id, key, request)
        if not planned.ok:
            with self._lock:
                self._inflight.discard(key)
            self._count(SUBMIT_REFUSALS, REFUSE_BOOK)
            self._record(DEGRADED_BOOK, f"plan: {planned.refusal}")
            return f"{REFUSE_BOOK}: the run book could not be written; nothing was sent."
        pending = _Pending(key)
        self._dispatch(pending, request, turn, self._bounded(budget))
        elapsed = round(self._monotonic() - started, 3)
        with self._lock:
            self._last_submit_s = elapsed
        self._log("runs-submit", elapsed_s=elapsed, done=not pending.gave_up)
        if pending.gave_up:
            self._count("submit_timeouts", REFUSE_TIMEOUT)
            self._record(DEGRADED_SUBMIT_TIMEOUT, f"no answer within {self._submit_deadline} s")
            return (
                f"{REFUSE_TIMEOUT}: the control plane did not answer in time, so the run is "
                "not confirmed and may still start. Say so in one short sentence."
            )
        self._settle(pending)
        return self._answer(pending, harness)

    def _answer(self, pending: _Pending, harness: str) -> str:
        """The turn's answer for a submit that came back in time."""
        if pending.outcome == KEPT:
            self._count("submits")
            return (
                f"{STARTED} {run_token(pending.run_id)}: the run is queued on {harness}. Tell "
                "the user in one short sentence what you started; its result will arrive later."
            )
        if pending.outcome == UNCONFIRMED:
            self._count(SUBMIT_REFUSALS, REFUSE_UNCONFIRMED)
            self._unconfirmed(pending)
            return (
                f"{REFUSE_UNCONFIRMED}: the control plane's answer was lost, so the run is not "
                "confirmed; it is sent again with the same key and may still start. Say so in "
                "one short sentence."
            )
        result = pending.result
        return self._submit_failed(result if isinstance(result, BaseException) else BadAnswer())

    def _submit_failed(self, exc: BaseException) -> str:
        if isinstance(exc, CoreRefused):
            code = code_of(exc)
            self._count(SUBMIT_REFUSALS, REFUSE_CORE)
            self._record(DEGRADED_SUBMIT_REFUSED, f"the core refused the submit: {code}")
            return f"{REFUSE_CORE} ({code}): the run was not started. Say so in one short sentence."
        self._count(SUBMIT_REFUSALS, REFUSE_UNAVAILABLE)
        self._record(DEGRADED_SUBMIT_UNAVAILABLE, f"submit: {type(exc).__name__}")
        return (
            f"{REFUSE_UNAVAILABLE}: the control plane is not answering, so the run was not "
            "started. Say so in one short sentence."
        )

    # -- stop (the turn thread) ----------------------------------------------------------
    def _target(self, run_id: Optional[str], turn: TurnRef) -> Optional[Any]:
        runs = self.book.unfinished()
        if run_id is not None:
            return next((r for r in runs if r.run_id == run_id), None)
        mine = [r for r in runs if r.conversation_id == turn.conversation_id]
        return mine[-1] if mine else None

    def _pending_key(self, turn: TurnRef) -> Optional[str]:
        """This conversation's latest submit that has no answer yet."""
        mine = [
            r.key for r in self.book.pending_submits() if r.conversation_id == turn.conversation_id
        ]
        return mine[-1] if mine else None

    def _bounded(self, budget: Optional[float]) -> float:
        return self._submit_deadline if budget is None else min(self._submit_deadline, budget)

    def can_stop(self, run_id: Optional[str], turn: TurnRef) -> bool:
        """Is there a run to stop: the named unfinished run, or this conversation's latest
        unfinished run or not-yet-confirmed submit?"""
        if self._target(run_id, turn) is not None:
            return True
        return run_id is None and self._pending_key(turn) is not None

    def cancel(self, run_id: Optional[str], turn: TurnRef, budget: Optional[float] = None) -> str:
        """Cancel a run with its token, within :data:`SUBMIT_DEADLINE_S`; a stop said while
        the submit is pending is sent when the run arrives."""
        run = self._target(run_id, turn)
        if run is None or not run.run_id:
            return self._cancel_pending(run_id, turn)
        box: list[Any] = []
        worker = threading.Thread(
            target=self._send_cancel, args=(run, box), name="embodiment-runs-cancel"
        )
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._bounded(budget))
        answer = _answer_in(box)  # the worker thread fills the box
        if answer is _NO_ANSWER:
            self._count(CANCEL_REFUSALS, REFUSE_TIMEOUT)
            self._record(DEGRADED_CANCEL, f"no answer within {self._submit_deadline} s")
            return f"{REFUSE_TIMEOUT}: the stop was sent but not confirmed. Say so briefly."
        if isinstance(answer, CoreRefused):
            code = code_of(answer)
            self._count(CANCEL_REFUSALS, REFUSE_CORE)
            self._record(DEGRADED_CANCEL, f"cancel {run.run_id}: {code}")
            return f"{REFUSE_CORE} ({code}): the run was not stopped. Say so briefly."
        if isinstance(answer, BaseException):
            # the core did not answer: it refused nothing (review of t18, finding 2)
            self._count(CANCEL_REFUSALS, REFUSE_UNAVAILABLE)
            self._record(DEGRADED_CANCEL, f"cancel {run.run_id}: {_CORE_BUSY}")
            return (
                f"{REFUSE_UNAVAILABLE}: the control plane is not answering, so the run was "
                "not stopped. Say so briefly."
            )
        self._count(CANCELS)
        self._log("runs-cancel", run_id=run.run_id)
        return (
            f"{CANCEL_SENT} {run_token(run.run_id)}: the run is being stopped. Say so in one "
            "sentence."
        )

    def _cancel_pending(self, run_id: Optional[str], turn: TurnRef) -> str:
        key = self._pending_key(turn) if run_id is None else None
        if key is None:
            return self.nothing_to_stop()
        with self._lock:
            self._stop_wanted.add(key)
        self._log("runs-cancel-pending", key=key)
        return (
            f"{CANCEL_PENDING}: the run is not confirmed yet; it is stopped as soon as it "
            "is. Say so in one sentence."
        )

    def _send_cancel(self, run: Any, box: list[Any]) -> None:
        """Cancel with the run's token; a run whose token never came back (a resend that
        the core replayed) is cancelled as the socket's owner, which the run records."""
        token = self.book.token(run.run_id)
        options = {"reason": "the operator said stop", "idempotency_key": f"{run.key}-cancel"}
        try:
            if token:
                box.append(self._sender.cancel(run.run_id, run_token=token, **options))
            else:
                box.append(self._sender.cancel(run.run_id, without_token=True, **options))
        except (ClientError, ValueError, OSError) as exc:
            box.append(exc)

    # -- for the run controls (t16) ------------------------------------------------------
    @property
    def deadline(self) -> float:
        """The longest a turn or a route waits for the core (the submit's deadline)."""
        return self._submit_deadline

    def publish_event(self, kind: str, data: dict[str, Any]) -> None:
        """Publish a bus event through the daemon's hook (local-only kinds)."""
        self._publish(kind, data)

    def note_tool(
        self, started: bool, sent: bool, refused: Optional[str] = None, turn: Any = None
    ) -> None:
        """A run tool was called in a turn: counted, whether it started or sent, and the
        code of a refusal: counted by code and recorded as one line with the tool's name
        and the code only (:meth:`note_refusal`).

        This thread also keeps a record of the *turn* (any value naming it): what acted in
        it and its last refusal (:meth:`turn_outcome`), so a reply after a refused call
        never denies a run another call of the same turn started (review of t18, finding
        3). A call in another turn than the one recorded starts the record again."""
        with self._lock:
            self._tool_calls += 1
            self._tool_started += int(started)
            self._tool_sent += int(sent)
        self._here.last = refused
        if getattr(self._here, "turn", None) != turn or not hasattr(self._here, "acted"):
            self._here.turn, self._here.acted, self._here.turn_refused = turn, (), None
        for kind, did in ((TURN_STARTED, started), (TURN_SENT, sent)):
            if did and kind not in self._here.acted:
                self._here.acted = (*self._here.acted, kind)
        if refused is not None:
            self._here.turn_refused = refused

    def turn_outcome(self) -> tuple[tuple[str, ...], Optional[str]]:
        """This thread's current turn: what its run tools did (:data:`TURN_STARTED`,
        :data:`TURN_SENT`, in the order first done) and its last refusal's code."""
        return getattr(self._here, "acted", ()), getattr(self._here, "turn_refused", None)

    def run_tool_called(self, turn: Any) -> bool:
        """Whether a run tool was called on this thread in *turn* (acted, refused or
        neither): the run-claim check reads a reply only when none was
        (:mod:`embodiment.runs.claims`)."""
        return hasattr(self._here, "acted") and getattr(self._here, "turn", None) == turn

    def begin_tool(self) -> None:
        """A run tool call starts on this thread: nothing recorded for it yet."""
        self._here.recorded = False

    def note_refusal(self, tool: str, code: str) -> None:
        """One refused run tool call: counted by code; and one ledger line with the tool and
        the code only, unless its own path (the gate, the guard, the submit) already
        recorded one for this call: one line per refused call, never two."""
        with self._lock:
            self._tool_refusals[code] = self._tool_refusals.get(code, 0) + 1
        if not getattr(self._here, "recorded", False):
            self._record(DEGRADED_TOOL_REFUSED, f"{tool}: {code}")

    def last_tool_code(self) -> Optional[str]:
        """The code of this thread's last run tool call when it was refused, else ``None``."""
        return getattr(self._here, "last", None)

    def tool_counts(self) -> tuple[int, int, int]:
        """Run tool calls, the runs they started, the stops, steers and answers they sent."""
        with self._lock:
            return self._tool_calls, self._tool_started, self._tool_sent

    def nothing_to_stop(self) -> str:
        """The refusal for a stop with no run to stop: counted, nothing sent."""
        self._count(CANCEL_REFUSALS, REFUSE_NO_RUN)
        return f"{REFUSE_NO_RUN}: there is no unfinished run to stop. Say so briefly."

    def call_core(self, call: Callable[[Any], Any], *, reader: bool = False) -> CoreCall:
        """Run ``call(client)`` on a thread of its own and wait at most :attr:`deadline`.

        ``reader`` picks the short-timeout client (reads); else the sender's (a keyed
        request that retries itself). A raised client error is returned, never raised;
        a call past the deadline is abandoned and reported as ``timed_out``; anything else
        it raises is returned at once as a ``fault`` and recorded."""
        box: list[CoreCall] = []

        def work() -> None:
            try:
                box.append(CoreCall(value=call(self._reader if reader else self._sender)))
            except (ClientError, ValueError, OSError) as exc:
                box.append(CoreCall(error=exc))
            except Exception as exc:  # noqa: BLE001  # a fault is returned, never a false timeout
                box.append(CoreCall(error=exc, fault=True))
                self._record(DEGRADED_CALL_FAULT, type(exc).__name__)

        worker = threading.Thread(target=work, name="embodiment-runs-control")
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._submit_deadline)
        return box[0] if box else CoreCall(timed_out=True)

    # -- the lane's thread ---------------------------------------------------------------
    def start(self) -> None:
        """Put the book's tokens in the scrub set, then start following. Idempotent."""
        for run in self.book.unfinished():
            token = self.book.token(run.run_id) if run.run_id else None
            if token:
                self._add_secret(token)
        if self._thread is not None:
            return
        thread = threading.Thread(target=self._work, name="embodiment-runs", daemon=True)
        self._thread = thread
        thread.start()

    def request_stop(self) -> None:
        """Ask the thread to end; :meth:`stop` waits for it."""
        self._stop.set()

    def stop(self, deadline: float) -> bool:
        """Stop the thread within *deadline*. True when it ended."""
        self._stop.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, float(deadline)))
        return not thread.is_alive()

    def _work(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self._tick())

    def _tick(self) -> float:
        """One round; the seconds to wait before the next."""
        try:
            self.round()
        except ClientError as exc:  # the core does not answer (or a wrong version)
            return self._core_down(exc)
        except Exception as exc:  # noqa: BLE001  # a fault pauses the lane; never a dead thread
            return self._fault(type(exc).__name__)
        with self._lock:
            self._faults.clear()  # the outage is over: the next fault is recorded again
        return self._poll_s

    def _fault(self, name: str) -> float:
        """Each distinct fault once per outage (not once per process), then a pause."""
        self._count("faults", DEGRADED_LANE_FAULT)
        with self._lock:
            new = name not in self._faults
            self._faults.add(name)
        if new:
            self._record(DEGRADED_LANE_FAULT, name)
        return self._retry_s

    def _core_down(self, exc: BaseException) -> float:
        with self._lock:
            was, self._core = self._core, "down"
            self._last_error = DEGRADED_CORE_DOWN
        if was != "down":
            self._record(DEGRADED_CORE_DOWN, f"the lane cannot read the core: {type(exc).__name__}")
        return self._retry_s

    def round(self) -> None:
        """One pass: resend the plans no turn is sending, then read every unfinished run.
        Raises only when the core does not answer."""
        answered = self._resend()
        answered += self._reading.read_all()
        if answered:  # only a call the core answered says it is up
            with self._lock:
                self._core = "up"

    def _resend(self) -> int:
        """Send again, with the same key and body, each plan no turn is sending. The book is
        read first and the set in flight checked per key under the lock, so a turn that
        plans meanwhile is never sent twice. How many the core answered."""
        answered = 0
        for run in self.book.pending_submits():
            if self._stop.is_set():
                break
            with self._lock:
                if run.key in self._inflight or self._monotonic() < self._resend_after.get(
                    run.key, 0.0
                ):
                    continue
                self._inflight.add(run.key)
            answered += int(self._resend_one(run))
        return answered

    def _resend_one(self, run: Any) -> bool:
        """Resend one plan; True when the core answered it."""
        request = run.request or {}
        if not all(request.get(k) for k in REQUEST_FIELDS):
            with self._lock:
                self._inflight.discard(run.key)
            self.book.abandon(run.key)
            self._record(DEGRADED_RESEND_REFUSED, f"key {run.key}: no request to resend")
            return False
        turn = TurnRef(run.conversation_id, request.get(TURN) or run.key, "")
        pending = _Pending(run.key, resend=True)
        self._dispatch(pending, request, turn)  # bounded: the lane stops within its slice
        if pending.gave_up:
            return False  # it settles on its own thread; the key stays in flight until then
        self._settle(pending)
        self._resent(pending)
        if isinstance(pending.result, CoreUnavailable):
            raise pending.result  # the core is down: the round ends and pauses
        return True

    def _resent(self, pending: _Pending) -> None:
        """Count a resend, pause a plan whose answer was lost again, record a refusal."""
        if pending.outcome == KEPT:
            self._count("resends")
            with self._lock:
                self._resend_after.pop(pending.key, None)
        elif pending.outcome == UNCONFIRMED:
            with self._lock:
                first = pending.key not in self._resend_after
                self._resend_after[pending.key] = self._monotonic() + RUN_RETRY_S
            if first and not isinstance(pending.result, CoreUnavailable):
                self._unconfirmed(pending)
        else:
            code = code_of(pending.result) if isinstance(pending.result, CoreRefused) else "other"
            self._record(DEGRADED_RESEND_REFUSED, f"key {pending.key}: the core refused it: {code}")

    def _submit_request(self, key: str, request: dict[str, str], turn: TurnRef) -> Any:
        """The one submit body, first send and resend alike (same key, same body)."""
        return self._sender.submit(
            self.config.agent_id,
            request[HARNESS],
            request[REPO],
            request[TASK],
            idempotency_key=key,
            caller_ref={
                "scheme": CALLER_REF_SCHEME,
                "values": {"conversation": turn.conversation_id, "turn": turn.turn_id},
            },
        )

    # -- status ---------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """``status()["runs"]``: on, counts by state, counters, the last error code."""
        by_state = dict.fromkeys(book_module.STATES, 0)
        for run in self.book.all():
            by_state[run.state] = by_state.get(run.state, 0) + 1
        thread = self._thread
        with self._lock:
            return {
                "enabled": True,
                "agent": self.config.agent_id,
                "harnesses": list(self.config.harnesses),
                "repos": list(self.config.repos),
                "lane": "running" if thread is not None and thread.is_alive() else "stopped",
                "core": self._core,
                "runs": by_state,
                **self._counts,
                "runs_failing": self._reading.failing(),
                "stops_pending": len(self._stop_wanted),
                "last_error": self._last_error,
                "last_submit_s": self._last_submit_s,
                "submit_deadline_s": self._submit_deadline,
                "unseen_arrivals": self.arrivals.unseen_count(),
                "tool_refusals": dict(self._tool_refusals),
                "gate": self.gate.status(),
            }


_COUNTERS = (
    "submits",
    SUBMIT_REFUSALS,
    "submit_timeouts",
    "late_submits",
    "resends",
    "refusals",
    "guarded",
    CANCELS,
    CANCEL_REFUSALS,
    "arrivals",
    "faults",
)


def off_status(config: RunsConfig) -> dict[str, Any]:
    """``status()["runs"]`` with the lane off: why, and nothing else."""
    return {"enabled": False, "error": config.error}
