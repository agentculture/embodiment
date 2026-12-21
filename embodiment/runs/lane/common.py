"""The runs lane's constants, result codes and small shared types (moved from
:mod:`embodiment.runs.lane`, which re-exports them)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from embodiment.runs.client import BadAnswer, CoreRefused, CoreUnavailable
from embodiment.runs.config import RunsConfig
from embodiment.runs.replies import ACTED_SENT, ACTED_STARTED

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
