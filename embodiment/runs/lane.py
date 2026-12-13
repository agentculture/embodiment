"""The runs lane: Gwen's runs in the culture-agents core, submitted, stopped and followed
(D5 t15; claims c7, c22, c56, c75; obligation o2).

What it does, and in what order:

- **Submit** (:meth:`RunsLane.submit`, called by the ``start_run`` tool on the turn
  thread). The idempotency key is written to the run book with the request
  (:meth:`~embodiment.runs.book.RunBook.plan`) before anything is sent; then the cited
  client's ``submit`` runs on a thread of its own and the turn waits at most
  :data:`SUBMIT_DEADLINE_S`. In time, the run id is kept with its token
  (``record_submitted``), the token joins the daemon's scrub set before anything else
  sees it, and the tool returns one sentence. A core that refuses or does not answer is
  a refusal code returned as a value and one recorded degradation; the turn is never
  parked and nothing raises into it.
- **Past the deadline** the turn gets a refusal (``run-refused-timeout``) and one
  degradation, and the submit is left to finish on its own thread. If the core's answer
  still comes, the run is kept (it exists on the core: it must be stoppable and its end
  must arrive); if it fails, the plan is abandoned. The planned run is never resent by
  this process, because the operator was told it did not start: only a daemon that died
  while a submit was in flight resends it after its restart, with the same key and body.
- **Follow** (:meth:`RunsLane.start`, a thread of its own, off the turn thread). Each
  unfinished run of the book is read by cursor with the cited ``follow_events``; an end,
  a question and a failure each become ONE arrival in the arrivals store (event id
  ``run:<run id>:<cursor>``, so a replay is a duplicate and adds nothing), a local-only
  ``run`` and ``arrival`` bus event are published, and the book's state and cursor are
  kept. After a restart, pending submits are resent with their stored keys and unfinished
  runs are attached to from their stored cursors. A core that does not answer is one
  degradation per outage and a pause of :data:`CORE_RETRY_S`, never a crash and never a
  busy loop.

The run token never reaches a log, an event, a status field, a prompt or the model: it
is read from the book only to cancel, and every degradation reason here is built from
codes and run ids alone.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Optional

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs.client import ClientError, ControlClient, CoreRefused
from embodiment.runs.client_events import EventGap, follow_events
from embodiment.runs.config import RunsConfig
from embodiment.runs.tool import TurnRef

#: How long the submit and the stop tools may hold the turn (c56, h43, obligation o2).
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
#: The cursor is written to the book at least every this many events (and at each arrival).
CURSOR_EVERY = 50
#: Events read per page.
PAGE = 50

#: The caller reference's scheme and value names (docs/d5/callers.md in culture-agents).
CALLER_REF_SCHEME = "embodiment"

#: Tool results. A start is one sentence the model can say; every refusal names its code.
STARTED = "run-started"
CANCEL_SENT = "run-cancel-sent"
REFUSE_TIMEOUT = "run-refused-timeout"
REFUSE_UNAVAILABLE = "run-refused-core-unavailable"
REFUSE_CORE = "run-refused-by-core"
REFUSE_BOOK = "run-refused-book"
REFUSE_NO_RUN = "run-refused-no-run"

#: Degradation codes (source ``runs``).
DEGRADED_SUBMIT_UNAVAILABLE = "runs-submit-unavailable"
DEGRADED_SUBMIT_REFUSED = "runs-submit-refused"
DEGRADED_SUBMIT_TIMEOUT = "runs-submit-timeout"
DEGRADED_BOOK = "runs-book-failed"
DEGRADED_GUARDED = "runs-guarded"
DEGRADED_CANCEL = "runs-cancel-failed"
DEGRADED_CORE_DOWN = "runs-lane-core-unavailable"
DEGRADED_RESEND_REFUSED = "runs-resend-refused"
DEGRADED_EVENT_GAP = "runs-event-gap"
DEGRADED_ARRIVAL = "runs-arrival-not-stored"
DEGRADED_RUN_GONE = "runs-run-gone"
DEGRADED_LANE_FAULT = "runs-lane-fault"

#: Bus kinds (``embodiment.bus``, both local only) and the ``run`` states the lane uses.
RUN_EVENT, ARRIVAL_EVENT = "run", "arrival"
RUN_SOURCE = "run"
BUS_FAILED = "failed"

#: The fields of a submit's request, kept in the run book while the run is planned.
TASK, REPO, HARNESS, TURN = "task", "repo", "harness", "turn"
REQUEST_FIELDS = (TASK, REPO, HARNESS)
#: Counters the tools move.
SUBMIT_REFUSALS, CANCEL_REFUSALS = "submit_refusals", "cancel_refusals"

#: A terminal run state on the core -> (the book's state, the bus state, the level).
#: A clean end is normal; a failure is normal (the spec's default level: it names urgent
#: only for a question that waits on the operator); a cancel the operator ordered is quiet.
_ENDINGS: dict[str, tuple[str, str, str]] = {
    "succeeded": (book_module.SUCCEEDED, "done", arrivals_module.NORMAL),
    "cancelled": (book_module.CANCELLED, "cancelled", arrivals_module.QUIET),
    "failed": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
    "timed_out": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
    "unanswered": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
    "unknown": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
}
_CORE_CODE = re.compile(r"[a-z_]{1,32}")


def _code_of(exc: BaseException) -> str:
    """The core's refusal code when it is a plain word; never the message."""
    code = getattr(exc, "code", "")
    return code if isinstance(code, str) and _CORE_CODE.fullmatch(code) else "other"


def _epoch(stamp: object, fallback: float) -> float:
    if isinstance(stamp, str):
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return fallback
    return fallback


def _ignore(*_args: Any, **_kwargs: Any) -> None:
    """The hook a lane uses until the daemon binds its own."""


@dataclass(frozen=True)
class CoreCall:
    """What one bounded call to the core produced: its value, the error it raised (a
    client error, never a token), or that the deadline passed first."""

    value: Any = None
    error: Optional[BaseException] = None
    timed_out: bool = False


@dataclass
class _Pending:
    """One submit on its own thread: its result, and whether the turn stopped waiting."""

    key: str
    result: Any = None
    done: bool = False
    gave_up: bool = False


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
        self._gone: set[str] = set()
        self._core = "unknown"
        self._counts = dict.fromkeys(_COUNTERS, 0)
        self._last_error: Optional[str] = None
        self._last_submit_s: Optional[float] = None
        self._tool_calls = self._tool_started = self._tool_sent = 0
        self.bind()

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

    def _record(self, code: str, reason: str, *, once: bool = False) -> None:
        self._record_hook(code, reason, once=once)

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
        return run_id

    # -- submit (the turn thread) --------------------------------------------------------
    def submit(self, task: str, repo: str, harness: str, turn: TurnRef) -> str:
        """Submit a run within :data:`SUBMIT_DEADLINE_S`; a sentence or a refusal code."""
        started = self._monotonic()
        key = f"gwen-{uuid.uuid4().hex}"
        with self._lock:
            self._inflight.add(key)
        request = {TASK: task, REPO: repo, HARNESS: harness, TURN: turn.turn_id}
        planned = self.book.plan(turn.conversation_id, key, request)
        if not planned.ok:
            self._forget(key)
            self._count(SUBMIT_REFUSALS, REFUSE_BOOK)
            self._record(DEGRADED_BOOK, f"plan: {planned.refusal}")
            return f"{REFUSE_BOOK}: the run book could not be written; nothing was sent."
        pending = _Pending(key)
        worker = threading.Thread(
            target=self._send, args=(pending, request, turn), name="embodiment-runs-submit"
        )
        worker.daemon = True
        worker.start()
        worker.join(timeout=max(0.0, self._submit_deadline - (self._monotonic() - started)))
        with self._lock:
            pending.gave_up = not pending.done
        elapsed = round(self._monotonic() - started, 3)
        with self._lock:
            self._last_submit_s = elapsed
        self._log("runs-submit", elapsed_s=elapsed, done=not pending.gave_up)
        if pending.gave_up:
            self._count("submit_timeouts", REFUSE_TIMEOUT)
            self._record(DEGRADED_SUBMIT_TIMEOUT, f"no answer within {self._submit_deadline} s")
            return (
                f"{REFUSE_TIMEOUT}: the control plane did not answer in time, so the run is "
                "not confirmed. Say so in one short sentence."
            )
        return self._settled(key, pending.result, harness)

    def _send(self, pending: _Pending, request: dict[str, str], turn: TurnRef) -> None:
        """The submit itself, on its own thread; settles late when the turn gave up."""
        try:
            result: Any = self._submit_request(pending.key, request, turn)
        except (ClientError, ValueError, OSError) as exc:
            result = exc
        with self._lock:
            pending.result = result
            pending.done = True
            late = pending.gave_up
        if late:
            self._settle_late(pending.key, result)

    def _settled(self, key: str, result: Any, harness: str) -> str:
        """The turn's answer for a submit that came back in time."""
        if isinstance(result, BaseException):
            self.book.abandon(key)
            self._forget(key)
            return self._submit_failed(result)
        run_id = self._kept(key, result)
        self._forget(key)
        if run_id is None:
            return self._submit_failed(ValueError("no run id"))
        self._count("submits")
        return (
            f"{STARTED} {run_id}: the run is queued on {harness}. Tell the user in one short "
            "sentence what you started; its result will arrive later."
        )

    def _submit_failed(self, exc: BaseException) -> str:
        if isinstance(exc, CoreRefused):
            code = _code_of(exc)
            self._count(SUBMIT_REFUSALS, REFUSE_CORE)
            self._record(DEGRADED_SUBMIT_REFUSED, f"the core refused the submit: {code}")
            return f"{REFUSE_CORE} ({code}): the run was not started. Say so in one short sentence."
        self._count(SUBMIT_REFUSALS, REFUSE_UNAVAILABLE)
        self._record(DEGRADED_SUBMIT_UNAVAILABLE, f"submit: {type(exc).__name__}")
        return (
            f"{REFUSE_UNAVAILABLE}: the control plane is not answering, so the run was not "
            "started. Say so in one short sentence."
        )

    def _settle_late(self, key: str, result: Any) -> None:
        """The core answered after the turn gave up: keep the run, or close the plan."""
        if isinstance(result, BaseException) or self._kept(key, result) is None:
            self.book.abandon(key)
        else:
            self._count("late_submits")
        self._forget(key)

    def _forget(self, key: str) -> None:
        with self._lock:
            self._inflight.discard(key)

    # -- stop (the turn thread) ----------------------------------------------------------
    def _target(self, run_id: Optional[str], turn: TurnRef) -> Optional[Any]:
        runs = self.book.unfinished()
        if run_id is not None:
            return next((r for r in runs if r.run_id == run_id), None)
        mine = [r for r in runs if r.conversation_id == turn.conversation_id]
        return mine[-1] if mine else None

    def cancel(self, run_id: Optional[str], turn: TurnRef) -> str:
        """Cancel a run with its token, within :data:`SUBMIT_DEADLINE_S`."""
        run = self._target(run_id, turn)
        if run is None or not run.run_id:
            self._count(CANCEL_REFUSALS, REFUSE_NO_RUN)
            return f"{REFUSE_NO_RUN}: there is no unfinished run to stop. Say so briefly."
        box: list[Any] = []
        worker = threading.Thread(
            target=self._send_cancel, args=(run, box), name="embodiment-runs-cancel"
        )
        worker.daemon = True
        worker.start()
        worker.join(timeout=self._submit_deadline)
        if not box:
            self._count(CANCEL_REFUSALS, REFUSE_TIMEOUT)
            self._record(DEGRADED_CANCEL, f"no answer within {self._submit_deadline} s")
            return f"{REFUSE_TIMEOUT}: the stop was sent but not confirmed. Say so briefly."
        if isinstance(box[0], BaseException):
            code = _code_of(box[0]) if isinstance(box[0], CoreRefused) else "unavailable"
            self._count(CANCEL_REFUSALS, REFUSE_CORE)
            self._record(DEGRADED_CANCEL, f"cancel {run.run_id}: {code}")
            return f"{REFUSE_CORE} ({code}): the run was not stopped. Say so briefly."
        self._count("cancels")
        self._log("runs-cancel", run_id=run.run_id)
        return f"{CANCEL_SENT} {run.run_id}: the run is being stopped. Say so in one sentence."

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

    def note_tool(self, started: bool, sent: bool) -> None:
        """A run tool was called in a turn: counted, and whether it started or sent."""
        with self._lock:
            self._tool_calls += 1
            self._tool_started += int(started)
            self._tool_sent += int(sent)

    def tool_counts(self) -> tuple[int, int, int]:
        """Run tool calls, the runs they started, the stops, steers and answers they sent."""
        with self._lock:
            return self._tool_calls, self._tool_started, self._tool_sent

    def call_core(self, call: Callable[[Any], Any], *, reader: bool = False) -> CoreCall:
        """Run ``call(client)`` on a thread of its own and wait at most :attr:`deadline`.

        ``reader`` picks the short-timeout client (reads); else the sender's (a keyed
        request that retries itself). A raised client error is returned, never raised;
        a call past the deadline is abandoned and reported as ``timed_out``."""
        box: list[CoreCall] = []

        def work() -> None:
            try:
                box.append(CoreCall(value=call(self._reader if reader else self._sender)))
            except (ClientError, ValueError, OSError) as exc:
                box.append(CoreCall(error=exc))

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
            wait = self._poll_s
            try:
                self.round()
            except ClientError as exc:  # not answering, a wrong version or a bad answer
                wait = self._core_down(exc)
            except Exception as exc:  # noqa: BLE001  # a fault pauses the lane; never a dead thread
                self._count("faults", DEGRADED_LANE_FAULT)
                self._record(DEGRADED_LANE_FAULT, type(exc).__name__, once=True)
                wait = self._retry_s
            self._stop.wait(wait)

    def _core_down(self, exc: BaseException) -> float:
        with self._lock:
            was, self._core = self._core, "down"
            self._last_error = DEGRADED_CORE_DOWN
        if was != "down":
            self._record(DEGRADED_CORE_DOWN, f"the lane cannot read the core: {type(exc).__name__}")
        return self._retry_s

    def round(self) -> None:
        """One pass: resend what a crash left planned, then read every unfinished run."""
        self._resend()
        for run in self.book.unfinished():
            if self._stop.is_set():
                return
            if run.run_id not in self._gone:
                self._follow(run)
        with self._lock:
            self._core = "up"

    def _resend(self) -> None:
        """Send again, with the same key and body, each submit a crash left planned."""
        with self._lock:
            inflight = set(self._inflight)
        for run in self.book.pending_submits():
            if run.key not in inflight and not self._stop.is_set():
                self._resend_one(run)

    def _resend_one(self, run: Any) -> None:
        request = run.request or {}
        if not all(request.get(k) for k in REQUEST_FIELDS):
            self.book.abandon(run.key)
            self._record(DEGRADED_RESEND_REFUSED, "a planned submit has no request to resend")
            return
        turn = TurnRef(run.conversation_id, request.get(TURN) or run.key, "")
        try:
            result = self._submit_request(run.key, request, turn)
        except CoreRefused as exc:
            self.book.abandon(run.key)
            self._record(DEGRADED_RESEND_REFUSED, f"the core refused a resend: {_code_of(exc)}")
            return
        if self._kept(run.key, result) is not None:
            self._count("resends")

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

    def _follow(self, run: Any) -> None:
        """Read *run*'s new events from its stored cursor until the core has no more."""
        after = int(run.cursor) if run.cursor and run.cursor.isdigit() else 0
        last, saved, seen = after, after, 0
        events = follow_events(
            self._reader, run.run_id, after, limit=PAGE, poll=0, max_idle=1, sleep=_ignore
        )
        try:
            for event in events:
                last, seen = int(event["cursor"]), seen + 1
                if self._on_event(run, event) or seen % CURSOR_EVERY == 0:
                    self.book.record_cursor(run.run_id, str(last))
                    saved = last
                if self._stop.is_set():
                    break
        except EventGap as gap:
            self._record(DEGRADED_EVENT_GAP, f"{run.run_id}: missing events before {gap.got}")
            last = gap.got - 1
        except CoreRefused as exc:
            self._refused_run(run, exc)
        finally:
            events.close()
            if last != saved:
                self.book.record_cursor(run.run_id, str(last))

    def _refused_run(self, run: Any, exc: CoreRefused) -> None:
        """The core will not read this run: removed (``not_found``) is gone, never failed."""
        if exc.code != "not_found":
            self._record(DEGRADED_CORE_DOWN, f"{run.run_id}: {_code_of(exc)}", once=True)
            return
        self._gone.add(run.run_id)
        self.arrivals.mark_run_gone(run.run_id)
        self._run_event(run.run_id, "gone", run.conversation_id)
        self._record(DEGRADED_RUN_GONE, f"{run.run_id}: the core no longer has this run")

    # -- one event ------------------------------------------------------------------------
    def _on_event(self, run: Any, event: dict[str, Any]) -> bool:
        """Turn an end, a question or a failure into one arrival. True when it was one."""
        kind, data = event.get("kind"), event.get("data")
        data = data if isinstance(data, dict) else {}
        ending = _ENDINGS.get(data.get("to")) if kind == "run.state" else None
        if kind == "run.question":
            text = _question_text(data.get("question"))
            self._arrive(run, event, arrivals_module.URGENT, "question", text)
            return True
        if ending is None:
            return False
        state, bus_state, level = ending
        text = self._ending_text(run, data, bus_state)
        self._arrive(run, event, level, bus_state, text)
        self.book.set_state(run.run_id, state)
        return True

    def _ending_text(self, run: Any, data: dict[str, Any], bus_state: str) -> str:
        """What the run said at its end (untrusted text, fenced by whoever reads it)."""
        reason = data.get("reason")
        reason = reason if isinstance(reason, str) else ""
        if bus_state != "done":
            return reason or f"The run ended: {data.get('to')}."
        try:
            result = self._reader.result(run.run_id)
        except ClientError:
            return reason or "The run succeeded."
        final = result.get("final_message") or result.get("summary")
        return final if isinstance(final, str) and final else "The run succeeded."

    def _arrive(self, run: Any, event: dict[str, Any], level: str, kind: str, text: str) -> None:
        event_id = f"run:{run.run_id}:{event.get('cursor')}"
        if self.arrivals.get(event_id) is not None:
            return  # a replayed event: already an arrival, nothing again
        added = self.arrivals.add(
            event_id,
            level,
            RUN_SOURCE,
            text,
            _epoch(event.get("time"), self._clock()),
            origin=arrivals_module.ORIGIN_RUN,
            conversation_id=run.conversation_id,
            run_id=run.run_id,
            kind=kind,
        )
        if added.status != arrivals_module.STORED:
            if not added.ok:
                self._record(DEGRADED_ARRIVAL, f"{run.run_id}: {added.status}")
            return
        self._count("arrivals")
        arrival = added.arrival or {}
        self._run_event(run.run_id, kind, run.conversation_id)
        self._publish(
            ARRIVAL_EVENT,
            {
                "id": event_id,
                "level": level,
                "source": RUN_SOURCE,
                "conversation_id": run.conversation_id,
                "seen": False,
                "at": arrival.get("received_at", self._clock()),
                "run_id": run.run_id,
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
                "last_error": self._last_error,
                "last_submit_s": self._last_submit_s,
                "submit_deadline_s": self._submit_deadline,
                "unseen_arrivals": self.arrivals.unseen_count(),
            }


_COUNTERS = (
    "submits",
    SUBMIT_REFUSALS,
    "submit_timeouts",
    "late_submits",
    "resends",
    "refusals",
    "guarded",
    "cancels",
    CANCEL_REFUSALS,
    "arrivals",
    "faults",
)


def _question_text(question: object) -> str:
    """A question's text and its choices' labels, as one plain line (untrusted)."""
    if not isinstance(question, dict):
        return "The run asks a question."
    text = question.get("text") if isinstance(question.get("text"), str) else ""
    labels = [
        c["label"]
        for c in question.get("choices") or []
        if isinstance(c, dict) and isinstance(c.get("label"), str)
    ]
    if labels:
        text = f"{text} (choices: {', '.join(labels)})"
    return text or "The run asks a question."


def off_status(config: RunsConfig) -> dict[str, Any]:
    """``status()["runs"]`` with the lane off: why, and nothing else."""
    return {"enabled": False, "error": config.error}
