"""Reading Gwen's runs from the core, one run at a time (D5 t15; c7, h4; the review's M1,
M2 and S6).

The runs lane (:mod:`embodiment.runs.lane`) calls :meth:`RunReader.read_all` once a round.
For each unfinished run of the run book it reads the new events by cursor with the cited
``follow_events`` and turns an end, a question and a failure into ONE arrival each.

The rules a reader of this module may rely on:

- **One run never stops the others.** Any failure while one run is read (a refusal, an
  answer that is not the contract's shape, a malformed page) is that run's: it is recorded
  once per run and cause, and the run is read again after a pause that doubles each time,
  from :data:`RUN_RETRY_S` up to :data:`MAX_RUN_PAUSE_S`. It is never dropped. Only a core
  that does not answer (``CoreUnavailable``) ends the round: that is the core being down.
- **An arrival is on disk before its event is passed.** The cursor moves past an end or a
  question, and a run becomes terminal in the book, only once its arrival is stored (or
  was stored before: a duplicate). An arrival that could not be stored stops that run for
  this round; the same event is read again next round.
- **A run leaves the reading for good** when its terminal event is read, when the core
  says it is terminal although no terminal event was read (its state is taken from the
  core's answer, with one arrival by the same rules), or when the core no longer has it
  (``not_found``: the book's ``gone``, never ``failed``; its token is dropped).

Every degradation reason here is built from codes, run ids and cursors; never a token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Optional

from embodiment.arrivals import store as arrivals_module
from embodiment.runs import book as book_module
from embodiment.runs.client import CoreRefused, CoreUnavailable
from embodiment.runs.client_events import EventGap, follow_events

#: The first pause before a run that could not be read is read again, in seconds.
RUN_RETRY_S = 30.0
#: The longest pause between two reads of a run that keeps failing (it is never dropped).
MAX_RUN_PAUSE_S = 1800.0
#: The cursor is written to the book at least every this many events (and at each arrival).
CURSOR_EVERY = 50
#: Events read per page.
PAGE = 50

DEGRADED_EVENT_GAP = "runs-event-gap"
DEGRADED_ARRIVAL = "runs-arrival-not-stored"
DEGRADED_RUN_GONE = "runs-run-gone"
DEGRADED_RUN_UNREADABLE = "runs-run-unreadable"

#: The run reader's source, which the inlet refuses from a relay (the store names it).
RUN_SOURCE = arrivals_module.RUN_SOURCE
BUS_FAILED = "failed"
#: The event id of an end taken from the core's answer rather than from an event.
TERMINAL_EVENT = "terminal"

#: A terminal run state on the core -> (the book's state, the bus state, the level).
#: A clean end is normal; a failure is normal (the spec's default level: it names urgent
#: only for a question that waits on the operator); a cancel the operator ordered is quiet.
ENDINGS: dict[str, tuple[str, str, str]] = {
    "succeeded": (book_module.SUCCEEDED, "done", arrivals_module.NORMAL),
    "cancelled": (book_module.CANCELLED, "cancelled", arrivals_module.QUIET),
    "failed": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
    "timed_out": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
    "unanswered": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
    "unknown": (book_module.FAILED, BUS_FAILED, arrivals_module.NORMAL),
}
_CORE_CODE = re.compile(r"[a-z_]{1,32}")


def code_of(exc: BaseException) -> str:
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
    """``follow_events``'s wait: the lane paces its own rounds."""


class _NotStored(Exception):
    """An arrival could not be stored: this run stops for this round."""

    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class _Failing:
    """A run that could not be read: why, the current pause, and when to read it again."""

    cause: str
    pause: float
    next_at: float


class _Watching:
    """The reader, keeping the last ``show`` answer ``follow_events`` asked for."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.shown: Optional[dict[str, Any]] = None

    def read_events(self, run_id: str, after: int = 0, limit: Optional[int] = None) -> Any:
        return self._client.read_events(run_id, after, limit)

    def show(self, run_id: str) -> Any:
        self.shown = self._client.show(run_id)
        return self.shown


@dataclass(frozen=True)
class ReaderHooks:
    """What the reader needs from the lane: the record, the bus, the counters, the clocks."""

    record: Callable[[str, str], None]
    run_event: Callable[[str, str, str], None]
    publish: Callable[[str, dict[str, Any]], None]
    count: Callable[[str], Any]
    clock: Callable[[], float]
    monotonic: Callable[[], float]
    stopping: Callable[[], bool]


class RunReader:
    """Reads every unfinished run; one run's failure is that run's alone."""

    def __init__(self, book: Any, arrivals: Any, reader: Any, hooks: ReaderHooks) -> None:
        self.book = book
        self.arrivals = arrivals
        self._reader = reader
        self._hooks = hooks
        self._failing: dict[str, _Failing] = {}

    def failing(self) -> int:
        """How many runs are waiting out a pause after a failed read."""
        return len(self._failing)

    def read_all(self) -> int:
        """One pass over the unfinished runs: how many were read without a failure.
        Raises only ``CoreUnavailable``."""
        read = 0
        for run in self.book.unfinished():
            if self._hooks.stopping():
                break
            if self._waiting(run.run_id):
                continue
            try:
                self._follow(run)
            except CoreUnavailable:
                raise
            except _NotStored as halt:
                self._failed(run.run_id, DEGRADED_ARRIVAL, halt.status, pause=False)
            except CoreRefused as exc:
                self._failed(run.run_id, DEGRADED_RUN_UNREADABLE, f"refused-{code_of(exc)}")
            except Exception as exc:  # noqa: BLE001  # one run's fault never stops the others
                self._failed(run.run_id, DEGRADED_RUN_UNREADABLE, type(exc).__name__)
            else:
                self._failing.pop(run.run_id, None)
                read += 1
        return read

    def _waiting(self, run_id: str) -> bool:
        failing = self._failing.get(run_id)
        return failing is not None and self._hooks.monotonic() < failing.next_at

    def _failed(self, run_id: str, code: str, cause: str, *, pause: bool = True) -> None:
        """Record a run's failure once per cause; pause it (doubling), never drop it."""
        before = self._failing.get(run_id)
        wait = 0.0
        if pause:
            wait = RUN_RETRY_S if before is None or not before.pause else before.pause * 2
            wait = min(wait, MAX_RUN_PAUSE_S)
        self._failing[run_id] = _Failing(cause, wait, self._hooks.monotonic() + wait)
        if before is None or before.cause != cause:
            self._hooks.record(code, f"{run_id}: {cause}")

    # -- one run --------------------------------------------------------------------------
    def _follow(self, run: Any) -> None:
        """Read *run*'s new events from its stored cursor until the core has no more."""
        after = int(run.cursor) if run.cursor and run.cursor.isdigit() else 0
        done, saved, seen = after, after, 0
        watch = _Watching(self._reader)
        events = follow_events(
            watch, run.run_id, after, limit=PAGE, poll=0, max_idle=1, sleep=_ignore
        )
        try:
            for event in events:
                cursor = int(event["cursor"])
                notable = self._on_event(run, event, str(cursor))
                done, seen = cursor, seen + 1
                if notable or seen % CURSOR_EVERY == 0:
                    self.book.record_cursor(run.run_id, str(done))
                    saved = done
                if self._hooks.stopping():
                    return
        except EventGap as gap:
            self._hooks.record(DEGRADED_EVENT_GAP, f"{run.run_id}: missing events before {gap.got}")
            done = gap.got - 1
        except CoreRefused as exc:
            if exc.code != "not_found":
                raise
            self._gone(run)
            return
        finally:
            events.close()
            if done != saved:
                self.book.record_cursor(run.run_id, str(done))
        self._ended_by_core(run, watch.shown)

    def _gone(self, run: Any) -> None:
        """The core no longer has this run: gone for good, never failed."""
        self.book.set_state(run.run_id, book_module.GONE)
        self.arrivals.mark_run_gone(run.run_id)
        self._hooks.run_event(run.run_id, book_module.GONE, run.conversation_id)
        self._hooks.record(DEGRADED_RUN_GONE, f"{run.run_id}: the core no longer has this run")

    def _ended_by_core(self, run: Any, shown: Optional[dict[str, Any]]) -> None:
        """The core says the run is terminal and every event was read, but no terminal
        event was among them: end it from the core's answer, by the same rules."""
        if not isinstance(shown, dict) or not shown.get("terminal"):
            return
        current = self.book.get(run.run_id)
        if current is None or current.state != book_module.ACTIVE:
            return
        state = shown.get("state")
        data = {"to": state if state in ENDINGS else "unknown", "reason": shown.get("state_reason")}
        stamp = shown.get("ended_at") or shown.get("updated_at")
        self._end(run, {"time": stamp}, data, TERMINAL_EVENT)

    # -- one event ------------------------------------------------------------------------
    def _on_event(self, run: Any, event: dict[str, Any], cursor: str) -> bool:
        """Turn an end, a question or a failure into one arrival. True when it was one."""
        kind, data = event.get("kind"), event.get("data")
        data = data if isinstance(data, dict) else {}
        if kind == "run.question":
            text = _question_text(data.get("question"))
            self._arrive(run, event, cursor, (arrivals_module.URGENT, "question", text))
            return True
        if kind != "run.state" or data.get("to") not in ENDINGS:
            return False
        self._end(run, event, data, cursor)
        return True

    def _end(self, run: Any, event: dict[str, Any], data: dict[str, Any], cursor: str) -> None:
        state, bus_state, level = ENDINGS[data["to"]]
        text = self._ending_text(run, data, bus_state)
        self._arrive(run, event, cursor, (level, bus_state, text))
        self.book.set_state(run.run_id, state)  # only once its arrival is on disk

    def _ending_text(self, run: Any, data: dict[str, Any], bus_state: str) -> str:
        """What the run said at its end (untrusted text, fenced by whoever reads it)."""
        reason = data.get("reason")
        reason = reason if isinstance(reason, str) else ""
        if bus_state != "done":
            return reason or f"The run ended: {data.get('to')}."
        try:
            result = self._reader.result(run.run_id)
        except Exception:  # noqa: BLE001  # the result is a nicety; the end still arrives
            return reason or "The run succeeded."
        final = (
            result.get("final_message") or result.get("summary")
            if isinstance(result, dict)
            else None
        )
        return final if isinstance(final, str) and final else "The run succeeded."

    def _arrive(
        self, run: Any, event: dict[str, Any], cursor: str, what: tuple[str, str, str]
    ) -> None:
        """Store one arrival; raise :class:`_NotStored` unless it is on disk."""
        level, kind, text = what
        event_id = f"run:{run.run_id}:{cursor}"
        if self.arrivals.get(event_id) is not None:
            return  # a replayed event: already an arrival, nothing again
        added = self.arrivals.add(
            event_id,
            level,
            RUN_SOURCE,
            text,
            _epoch(event.get("time"), self._hooks.clock()),
            origin=arrivals_module.ORIGIN_RUN,
            conversation_id=run.conversation_id,
            run_id=run.run_id,
            kind=kind,
        )
        if not added.ok:
            raise _NotStored(added.status)
        if added.status != arrivals_module.STORED:
            return
        self._hooks.count("arrivals")
        arrival = added.arrival or {}
        self._hooks.run_event(run.run_id, kind, run.conversation_id)
        self._hooks.publish(
            "arrival",
            {
                "id": event_id,
                "level": level,
                "source": RUN_SOURCE,
                "conversation_id": run.conversation_id,
                "seen": False,
                "at": arrival.get("received_at", self._hooks.clock()),
                "run_id": run.run_id,
            },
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
