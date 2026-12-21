"""The loop's exit, hook and degradation vocabularies and constants (moved from `loop`)."""

from __future__ import annotations

# ── exits ─────────────────────────────────────────────────────────────────────

#: The finish signal came back from the tool executor — an authoritative result.
EXIT_FINISHED = "finished"
#: The model ended a turn requesting no tool and never finished (a partial).
EXIT_STOPPED = "stopped"
#: ``max_steps`` model turns were spent without finishing (a partial).
EXIT_BUDGET = "budget"
#: The complete set of ways ``_work_loop`` can END. There is no fourth; see the
#: module docstring, and the AST tests that prove it structurally.
EXIT_REASONS = (EXIT_FINISHED, EXIT_STOPPED, EXIT_BUDGET)
#: NOT a loop exit — the state when the loop did not exit at all because an
#: injected seam raised. ``_work_loop`` never returns this and a test proves it;
#: only :func:`run` sets it, on the path where it catches, finalizes the partial
#: work, and re-raises as :class:`LoopAborted`.
#:
#: It exists because the alternative was dishonest: this defaulted to
#: ``EXIT_BUDGET``, so an abort three steps into a twenty-step drive reported
#: ``exit_reason="budget"`` — the loop claiming it had exhausted a budget it had
#: barely touched. Found by an independent review of this branch.
EXIT_ABORTED = "aborted"


# ── hook lifecycle ────────────────────────────────────────────────────────────

EVENT_TASK_START = "task_start"
EVENT_PRE_TOOL = "pre_tool"
EVENT_POST_TOOL = "post_tool"
EVENT_FINISH = "finish"
#: The four lifecycle events, in the order a full drive fires them.
HOOK_EVENTS = (EVENT_TASK_START, EVENT_PRE_TOOL, EVENT_POST_TOOL, EVENT_FINISH)
#: The events whose decisions the loop acts on. Exactly one, by design.
CONTROL_BEARING_EVENTS = (EVENT_PRE_TOOL,)

DECISION_ALLOW = "allow"
DECISION_DENY = "deny"
DECISION_REWRITE = "rewrite"
DECISION_OBSERVE = "observe"
#: Decisions that end the ``pre_tool`` scan. ``allow``/``observe`` never do.
_DECISIVE = (DECISION_DENY, DECISION_REWRITE)


# ── degradation vocabulary (C3) ───────────────────────────────────────────────

#: An attachment named by the task could not be read into a content part.
DEGRADED_ATTACHMENT = "attachment-unreadable"
#: A tool call's ``arguments`` were not JSON-serializable (a seam-supplied
#: ``Path``/``set``/custom object) and were coerced on the way to the wire.
#: This has its own code rather than borrowing ``attachment-unreadable``: C3
#: makes degradation *observable*, and an operator who sees an attachment code
#: goes looking at the task's media, not at what a seam returned.
DEGRADED_TOOL_ARGUMENTS = "tool-arguments-unserializable"
#: A degradable completion error was retried against a smaller window.
DEGRADED_CONTEXT_OVERFLOW = "context-overflow-retry"
#: The shrink-and-retry ladder hit its floor or cap; the partial is preserved.
DEGRADED_OVERFLOW_EXHAUSTED = "context-overflow-exhausted"
#: The endpoint refused media parts; the history was flattened to text.
DEGRADED_MEDIA_REJECTED = "media-rejected"
#: The injected hook runner raised; the firing failed closed to a deny.
DEGRADED_HOOK_ERROR = "hook-error"
#: The injected progress sink raised. Observability never controls the loop.
DEGRADED_PROGRESS = "progress-sink-failed"
#: The injected observer raised; it is disabled for the rest of the drive.
DEGRADED_OBSERVER = "observer-failed"
#: The injected presence sink raised; the drive continues unattended.
DEGRADED_PRESENCE = "presence-failed"
#: The injected continuity seam raised at a boundary.
DEGRADED_CONTINUITY = "continuity-failed"
#: A tool asked to delegate and no child ran: either no ``SubagentFn`` was
#: injected, or the injected one returned ``None``. The acting model asked for
#: help and got none, which it must not learn about only by the work not
#: happening.
DEGRADED_SPAWN_UNAVAILABLE = "subagent-seam-absent"
#: The injected subagent seam raised, returned something unusable, or reported
#: spending more model turns than it was granted. NOT recorded for a spawn the
#: loop itself refused on allowance or budget — that is the bound working, and a
#: ledger that reports the design working claims a breakage that did not happen.
DEGRADED_SPAWN_FAILED = "subagent-spawn-failed"
#: An executor's own ``sub_results`` ledger named a child the loop had already
#: minted through the subagent seam. The loop keeps its own record and drops the
#: executor's duplicate: ``SubResult`` carries ``usage``, and its contract says a
#: reader sums children explicitly for a roll-up, so a doubled entry silently
#: doubles that child's cost. Recorded rather than dropped quietly (C3).
DEGRADED_SPAWN_DUPLICATE = "subagent-result-duplicate"
#: The forced final synthesis turn failed; the summary falls to its next rung.
DEGRADED_SYNTHESIS = "synthesis-failed"


# ── loop constants ────────────────────────────────────────────────────────────

#: Each reactive retry multiplies the window budget by this factor.
_OVERFLOW_SHRINK_FACTOR = 0.6

#: How many nudges a prose-only turn gets before the loop stops. Each nudge
#: costs a model turn from ``max_steps`` — a nudge can never buy an extra one.
_DEFAULT_CONTINUE_NUDGES = 1

_FINISH_NUDGE = (
    "You ended your turn without finishing and without requesting another tool. "
    "If your work is complete, finish now with your result as the summary. "
    "Otherwise continue by calling a tool — do not reply with prose alone."
)
_SYNTHESIS_PROMPT = (
    "You are out of steps. Stop using tools and answer the original request NOW, "
    "directly, from what you have already read. Do not request any more tools — write "
    "the most complete, useful answer you can from the context gathered so far."
)
_EMPTY_FINISH_PROMPT = (
    "You finished without a summary, but the summary IS your deliverable. Write your "
    "complete result NOW, directly, from what you have already read. Do not request "
    "any more tools."
)

#: The default system prompt names no tool: this loop must not assume a file or
#: shell surface exists (constraint C6). A host that has one says so itself.
_DEFAULT_SYSTEM = (
    "You are an agent working through a task with the tools you have been given. "
    "Use them to gather what you need, then finish with a short, complete summary "
    "of the result. Make the smallest change that satisfies the task."
)

#: Phase notices, fired through the progress sink with an EMPTY tool name — a
#: reserved sentinel, since a real tool always has one — so a sink renders them
#: as a standalone line rather than a step. A long completion is otherwise
#: indistinguishable from a hang.
_PHASE_THINKING = "thinking… (waiting on the model — this can be slow on a large model)"
_PHASE_SYNTHESIZING = (
    "synthesizing the final answer from what was read — this can take a while on a "
    "slow backend; it is working, not stalled…"
)

#: Literal finish-markup recovery: a served model sometimes emits its finish as
#: literal tool-call markup inside message content instead of a structured call.
#: The report exists — only the transport failed — so the loop re-parses that
#: shape rather than losing it to the nudge/stop path. Scanned with linear
#: ``str.find`` (no regex) so adversarial content cannot backtrack.
_FINISH_MARKER = "function=finish"
_SUMMARY_OPEN = "<parameter=summary>"
_SUMMARY_CLOSE = "</parameter>"
