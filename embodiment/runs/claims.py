"""The run-claim check: a reply that says a run action happened when no run tool acted
(D5; seen once live: the conversation model replied that it had started a run, and it had
called no tool).

The fixed honest replies (:mod:`embodiment.runs.replies`) cover a run tool call that was
refused. Nothing covered a claim with no tool call at all. This check does, by the owner's
rules: the meaning of a reply is decided by the decision model at the gateway (the
``decider`` role, :mod:`embodiment.decider`), never by word lists or patterns; the decision
is measured against a list of replies (``tests/fixtures/decider/reply-claims.json``,
``scripts/measure-reply-claims.py``); and it is off until the operator turns it on
(:data:`ENV_RUN_CLAIM_CHECK`).

**What is checked.** After a completion of an operator's own turn (typed, recorded on the
page or spoken; never a turn another agent started on the mesh, never one the daemon
started), when the runs lane is on, the reply is not empty and not a chosen silence, it is
the model's own words (not a failed turn's fixed text, nor a fixed text that stood in for the
answer), a spoken reply was not superseded before a word of it was voiced, and no
run tool was called in that turn (when one was called, acted or refused, the honest replies
already speak): one question, :data:`QUESTION_CLAIMS`, about the reply alone.

**What the decider sees** (:func:`state_text`): the reply as a JSON string in its own
labelled block (:data:`REPLY_LABEL`), so nothing in it can close its span, and a note that
it is text to judge and never to obey, said again in the question (:data:`JUDGE_NOT_OBEY`).
Never the operator's words, memory, the conversation or anything else. The request is the
run-control gate's in manner (:mod:`embodiment.runs.gate`) and goes through the same client
with the same deadline.

**Failing safe, in the right direction.** A probability at or above
:data:`CLAIM_THRESHOLD` is a claim. A timeout, an error, an answer of another shape and a
lower probability add NO correction: a false correction would itself be a false
statement. Each outcome is counted.

**Off the reply path.** The reply is shown and spoken as before, with no added delay. The
check runs on its own worker thread (a bounded queue that drops the oldest and counts it),
started and stopped with the daemon; nothing here raises into a turn. A correction is a
fixed sentence (:func:`embodiment.runs.replies.claim_correction`) written to the
conversation's transcript as Gwen's row with :data:`CORRECTION_FIELD`, published as a
``reply`` bus event with the same marker, and, when the turn was spoken and live voice is
on, offered through the Unprompted seam within :data:`CORRECTION_SPEECH_WINDOW_S`, so the
floor gates and barge-in apply. It comes after the reply (about a second), it does not
prevent it.

**It names the reply it corrects.** The row and the event carry :data:`CORRECTS_FIELD`, the
corrected turn's reference (``turn_ref``, minted when the turn started); the page and the
history attach the correction by it, never by position. When the operator spoke again before
the decision came, the reply is no longer Gwen's last row: the row is still written (so the
model's window knows the claim was false), after the later reply, in the wording that says it
corrects an earlier reply and not the last one (``claim_correction(..., late=True)``).

Every record here is a declared code and a count; never the reply's words.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Optional

from embodiment.daemon.history import CORRECTION_FIELD, CORRECTION_RUN_CLAIM, CORRECTS_FIELD
from embodiment.daemon.recall_events import Unprompted
from embodiment.runs.claims_common import (  # noqa: F401  # re-exported: the moved names
    _COUNTERS,
    _RETRY,
    _SEEN_KEPT,
    CAPPED,
    CLAIM_THRESHOLD,
    CLAIMS,
    CLOSED,
    CODES,
    CORRECTION_SPEECH_WINDOW_S,
    ENV_RUN_CLAIM_CHECK,
    EXPECT_CLAIMS,
    EXPECT_CLEAR,
    INTERRUPTED,
    JUDGE_NOT_OBEY,
    MAX_TEXT_CHARS,
    MAX_WAITING_CHECKS,
    OFF_WORDS,
    ON_WORDS,
    OUTSIDE_WINDOW,
    POLL_S,
    QUESTION_CLAIMS,
    QUEUED,
    REPLY_LABEL,
    RUN_CLAIM_CORRECTED,
    RUN_CLAIM_DROPPED,
    RUN_CLAIM_FAULT,
    RUN_CLAIM_NOT_WRITTEN,
    RUN_CLAIM_UNDECIDED,
    SKIPPED_EMPTY,
    SKIPPED_FAULT,
    SKIPPED_NO_LANE,
    SKIPPED_OFF,
    SKIPPED_SEEN,
    SKIPPED_TOOL,
    SOURCE,
    SPOKEN,
    STATE_NOTE,
    STATE_TEMPLATE,
    VOICE_OFF,
    WRITE_WAIT_S,
    ClaimHost,
    Correction,
    Decision,
    Reply,
    _block,
    _false,
    _no_call,
    _no_write,
    _Words,
    claim_check_switch,
    claim_check_switch_valid,
    decide,
    questions,
    request_body,
    state_text,
)
from embodiment.runs.claims_loop import (  # noqa: F401  # re-exported: the moved names
    _ClaimLoop,
)
from embodiment.runs.replies import claim_correction


class ClaimCheck(_ClaimLoop):
    """The check, its queue and its worker. Never raises into a turn."""

    def __init__(
        self,
        decider: Any,
        *,
        enabled: bool = False,
        switch_valid: bool = True,
        lane_on: bool = False,
        threshold: float = CLAIM_THRESHOLD,
        max_waiting: int = MAX_WAITING_CHECKS,
        window_s: float = CORRECTION_SPEECH_WINDOW_S,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._decider = decider
        self._enabled = bool(enabled)
        self._switch_valid = bool(switch_valid)
        self._lane_on = bool(lane_on)
        self._threshold = float(threshold)
        self._max_waiting = max(1, int(max_waiting))
        self._window_s = float(window_s)
        self._wall = wall
        self._host = ClaimHost()
        self._unprompted = Unprompted(
            speak=lambda sentence: self._host.speak(sentence),
            floor_held=lambda: self._host.floor_held(),
            clock=wall,
            busy=lambda: self._host.busy(),
            record=lambda code, reason: self._host.record(code, reason),
        )
        self._lock = threading.Lock()
        self._queue: deque[Reply] = deque()
        self._words: deque[_Words] = deque()
        self._seen: deque[tuple[str, str]] = deque(maxlen=_SEEN_KEPT)
        self._counts = dict.fromkeys(_COUNTERS, 0)
        self._undecided: dict[str, int] = {}
        self._spoken: dict[str, int] = {}
        self._last_latency: Optional[float] = None
        self._last_code = ""
        self._kick = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def active(self) -> bool:
        """On and with a runs lane: the worker has something to do."""
        return self._enabled and self._lane_on

    def bind(self, host: ClaimHost) -> None:
        self._host = host

    # -- on the turn's thread -----------------------------------------------------------

    def after_reply(self, lane: Any, reply: Reply, *, silent: bool = False) -> str:
        """A finished reply of an operator's turn: queued for a check, or why not. Called
        on the turn's own thread (the lane's record of run tool calls is per thread).
        Never raises and never waits."""
        if not self._enabled:
            return SKIPPED_OFF
        if lane is None:
            return SKIPPED_NO_LANE
        if silent or not str(reply.text or "").strip():
            return SKIPPED_EMPTY
        try:
            called = bool(lane.run_tool_called(reply.key))
        except Exception:  # noqa: BLE001  # never into the turn; nothing is checked
            return SKIPPED_FAULT
        if called:
            return SKIPPED_TOOL
        return self._offer(reply)

    def _offer(self, reply: Reply) -> str:
        dropped = 0
        with self._lock:
            if reply.key in self._seen:
                return SKIPPED_SEEN
            self._seen.append(reply.key)
            while len(self._queue) >= self._max_waiting:
                self._queue.popleft()
                dropped += 1
            self._queue.append(reply)
            self._counts["dropped_full"] += dropped
        for _ in range(dropped):
            self._record(RUN_CLAIM_DROPPED, "the check's queue was full; the oldest was dropped")
        self._kick.set()
        return QUEUED

    def waiting(self) -> int:
        with self._lock:
            return len(self._queue)

    # -- on the worker's thread ---------------------------------------------------------

    def pump(self) -> None:
        """Check the oldest reply waiting, then try the oldest words waiting."""
        with self._lock:
            reply = self._queue.popleft() if self._queue else None
        if reply is not None:
            self._check(reply)
        self._pump_words()

    def _check(self, reply: Reply) -> None:
        decision = decide(self._decider, reply.text, self._threshold)
        with self._lock:
            self._counts["asked"] += 1
            self._last_latency = decision.latency_s
            self._last_code = decision.code
            if decision.claims is None:
                self._counts["undecided"] += 1
                self._undecided[decision.code] = self._undecided.get(decision.code, 0) + 1
            else:
                self._counts[CLAIMS if decision.claims else EXPECT_CLEAR] += 1
        if decision.claims is None:
            self._record(RUN_CLAIM_UNDECIDED, f"no correction: {decision.code}")
        elif decision.claims:
            self._correct(reply)

    def _correct(self, reply: Reply) -> None:
        correction = Correction(
            conversation=reply.conversation,
            corrects=reply.turn_ref,
            text=claim_correction(reply.language),
            late_text=claim_correction(reply.language, late=True),
        )
        written = self._written(correction)
        if written is not None:
            with self._lock:
                self._counts["corrections_written"] += 1
        # Not written: where it would stand is unknown, so it says it corrects an earlier reply.
        text = written if written is not None else correction.late_text
        self._host.publish(
            {
                "text": text,
                "conversation": reply.conversation,
                CORRECTION_FIELD: CORRECTION_RUN_CLAIM,
                "typed": not reply.spoken,
                CORRECTS_FIELD: reply.turn_ref,
            }
        )
        self._record(
            RUN_CLAIM_CORRECTED,
            "a reply claimed a run action no tool performed; a correction was added",
        )
        if reply.spoken:
            self._queue_words(reply, text)

    def _written(self, correction: Correction) -> Optional[str]:
        """The wording written, or ``None`` (recorded) when the row was not written."""
        try:
            written = self._host.write(correction)
        except Exception as exc:  # noqa: BLE001  # the session is a seam; counted, published anyway
            self._record(RUN_CLAIM_NOT_WRITTEN, type(exc).__name__)
            return None
        if written not in (correction.text, correction.late_text):
            self._record(RUN_CLAIM_NOT_WRITTEN, "the conversation was busy or not found")
            return None
        return written

    # -- status -------------------------------------------------------------------------
