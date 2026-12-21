"""The bounded agentic tool-loop — perceive, decide, act, bounded by a budget.

The loop is the pump: handed a ``complete`` callable that performs *one* model
turn (given the running message list, return the assistant's reply and any tool
calls), it drives that callable until the model finishes, stops asking for
tools, or runs out of steps. It knows nothing about which model answers, which
tools exist, or which surface the operator is sitting at — all three arrive as
injected seams, so one loop is written here and imported per host instead of
reimplemented.

Termination is an honesty condition
-----------------------------------
:func:`_work_loop` has **exactly three** exits, and they are the only ones:

* :data:`EXIT_FINISHED` — the tool executor reported a finish;
* :data:`EXIT_STOPPED` — the model ended a turn asking for no tool and, even
  after the configured nudges, never finished;
* :data:`EXIT_BUDGET` — ``max_steps`` model turns were taken without finishing.

``_work_loop`` contains no ``raise`` of its own and returns nothing but those
three constants; ``tests/test_loop.py`` proves both structurally by AST. The one
remaining way out is an exception raised by the *injected* ``complete`` or
executor — the host's own failure surfacing — which :func:`run` catches to
finalize the partial :class:`~embodiment.contract.TaskResult` and re-raise as
:class:`LoopAborted`. Hooks add no exit path and cannot extend the budget: the
nudge for a prose-only turn spends model turns from the same ``max_steps``.

Delegation adds no exit either
------------------------------
A host may decompose work through the injected
:data:`~embodiment.subagent.SubagentFn` seam: its executor returns a
:class:`~embodiment.subagent.SpawnRequest` on a :class:`ToolOutcome`, and this
module mints the attenuated child, runs it through the seam, and charges what it
spent back to ``max_steps``. That is a *step*, not an exit — a spawn resolves
inside :func:`_run_tool_call` like any other tool call, and a refused or failed
spawn costs one self-correcting step exactly as a :class:`ToolError` does.

Two bounds hold at once, both by arithmetic (see :mod:`embodiment.subagent`):
the **spawn allowance** strictly decrements every generation, so depth and
subtree size are fixed before the first spawn; and **child turns draw from the
parent's pool**, so ``max_steps`` keeps meaning what it says. Neither can be
widened from here — this module never computes an allowance of its own, it only
calls :func:`~embodiment.subagent.attenuate`.

The hook lifecycle
------------------
Four events fire — ``task_start`` (once, before the loop), ``pre_tool`` (before
each tool executes), ``post_tool`` (after each tool *attempt*), and ``finish``
(once, on every loop exit including the aborted path). **Only ``pre_tool`` is
control-bearing:** its first decisive decision wins, where ``deny`` skips
execution (the reason is fed back to the model as the tool result) and
``rewrite`` swaps the call's arguments. ``task_start`` / ``post_tool`` /
``finish`` are observe-only — a ``deny`` or ``rewrite`` returned on them is
recorded and ignored. Every firing is appended to
:attr:`LoopOutcome.hook_firings` in order.

Hook *discovery* is not the loop's business. Upstream this module read
``.colleague/hooks.json`` from disk and spawned each entry as a child process;
here the whole thing arrives as one injected :data:`HookFn`, which is what keeps
process spawning, config-directory resolution and command quoting out of this
package entirely (constraint C6: nothing in ``embodiment`` may assume a shell,
because not every host that wants a presence has one).

Provenance and the extraction boundary (task t4)
------------------------------------------------
Extracted from colleague ``1.52.1``'s ``colleague/loop.py`` (4463 lines), whose
seams were already injection-shaped. Carried across: the turn loop and its three
exits, the per-call tool lifecycle, the hook lifecycle, the message-shaping
helpers, the initial-prompt build (including media content parts), the bounded
context window plus its shrink-and-retry degradation, the media-rejection
flatten, forced final synthesis, literal-finish-markup recovery, terminal
summary precedence, and the honest-incompletion classifier.

Deliberately left behind, because each served a colleague *policy* rather than
the loop — a reader expecting them should find them at their owning layer, not
here:

* a **default tool executor** — the host injects one, always (there is no
  ``ToolExecutor(repo_path)`` fallback, and no ``run_command`` approval policy:
  authority over a tool belongs to whoever built the executor);
* colleague's **subagent fan-out config** (``Spawns``, ``MAX_SUBAGENT_FANOUT``)
  — one ``int`` that dragged in a 3000-line config module. Delegation itself did
  NOT stay behind: it returned as the injected
  :data:`~embodiment.subagent.SubagentFn` seam described above, whose reach is
  computed here rather than read from a config file;
* the **pre-finish gates** (lint, test-integrity, affected-tests, coherence) and
  the **memory** recall/remember pair — the last two return as the
  :data:`ContinuityFn` boundaries below, which task t14 fills in;
* **fill-line / compaction / auto-split / backpressure / capacity / chaining**
  — context *economics*, one layer up from windowing;
* **flight control and telemetry** — both collapse into the single injected
  :data:`ObserverFn`, and the pilot-stop exit they justified is gone with them;
* the **unknown-tool streak guard**, whose ``tool_protocol`` exit was a fourth
  way out of the loop; an unknown tool now costs one self-correcting step and
  the budget bounds the damage;
* the **thin / meta finish** synthesis guards, which keyed off ``write_file`` /
  ``edit_file`` appearing in ``stats.tool_counts`` — a hard-coded tool surface
  this loop is not allowed to assume;
* **self-knowledge, senses injection, deepthink escalation, neighbour clones,
  escalation records** — product surfaces, not the pump.

Every ``contextlib.suppress(Exception)`` upstream became an explicit handler
that records a :class:`LoopDegradation` (constraint C3): observability may never
control the loop, but it may not fail silently either.
"""

from __future__ import annotations

from embodiment.contract import ModelResponse, ToolCall, WorkAborted
from embodiment.loop.constants import _DEFAULT_SYSTEM  # noqa: F401  # read by tests through here
from embodiment.loop.constants import (
    CONTROL_BEARING_EVENTS,
    DECISION_ALLOW,
    DECISION_DENY,
    DECISION_OBSERVE,
    DECISION_REWRITE,
    DEGRADED_ATTACHMENT,
    DEGRADED_CONTEXT_OVERFLOW,
    DEGRADED_CONTINUITY,
    DEGRADED_HOOK_ERROR,
    DEGRADED_MEDIA_REJECTED,
    DEGRADED_OBSERVER,
    DEGRADED_OVERFLOW_EXHAUSTED,
    DEGRADED_PRESENCE,
    DEGRADED_PROGRESS,
    DEGRADED_SPAWN_DUPLICATE,
    DEGRADED_SPAWN_FAILED,
    DEGRADED_SPAWN_UNAVAILABLE,
    DEGRADED_SYNTHESIS,
    DEGRADED_TOOL_ARGUMENTS,
    EVENT_FINISH,
    EVENT_POST_TOOL,
    EVENT_PRE_TOOL,
    EVENT_TASK_START,
    EXIT_ABORTED,
    EXIT_BUDGET,
    EXIT_FINISHED,
    EXIT_REASONS,
    EXIT_STOPPED,
    HOOK_EVENTS,
)
from embodiment.loop.hooks import _arguments_json  # noqa: F401  # read by tests through here
from embodiment.loop.run_loop import run
from embodiment.loop.seams import (
    CompleteFn,
    HookDecision,
    HookEvent,
    HookFiring,
    HookFn,
    LoopDegradation,
    LoopEvent,
    ObserverFn,
    ProgressFn,
    ToolError,
    ToolExecutor,
    ToolOutcome,
    UnknownToolError,
)
from embodiment.loop.types import (
    BOUNDARY_ACTION,
    BOUNDARY_COMPLETION,
    BOUNDARY_MEMORY,
    LOOP_BOUNDARIES,
    Boundary,
    ContinuityFn,
    LoopAborted,
    LoopControls,
    LoopOutcome,
    OperatorInboxFn,
    PresenceSink,
)
from embodiment.loop.work import _Work  # noqa: F401  # read by tests through here
from embodiment.subagent import (
    NO_SPAWNS,
    SPAWN_FAILED,
    SPAWN_GRANTED,
    SPAWN_REFUSED_ALLOWANCE,
    SPAWN_REFUSED_BUDGET,
    SPAWN_REFUSED_SEAM,
    SpawnRecord,
    SpawnRequest,
    SubagentCall,
    SubagentFn,
    SubagentResult,
    attenuate,
)

__all__ = [
    # exits
    "EXIT_FINISHED",
    "EXIT_STOPPED",
    "EXIT_BUDGET",
    "EXIT_ABORTED",
    "EXIT_REASONS",
    # hook lifecycle
    "EVENT_TASK_START",
    "EVENT_PRE_TOOL",
    "EVENT_POST_TOOL",
    "EVENT_FINISH",
    "HOOK_EVENTS",
    "CONTROL_BEARING_EVENTS",
    "DECISION_ALLOW",
    "DECISION_DENY",
    "DECISION_REWRITE",
    "DECISION_OBSERVE",
    "HookEvent",
    "HookDecision",
    "HookFiring",
    "HookFn",
    # tools
    "ToolError",
    "UnknownToolError",
    "ToolOutcome",
    "ToolExecutor",
    # observability
    "LoopEvent",
    "LoopDegradation",
    "ObserverFn",
    "ProgressFn",
    "DEGRADED_ATTACHMENT",
    "DEGRADED_CONTEXT_OVERFLOW",
    "DEGRADED_CONTINUITY",
    "DEGRADED_HOOK_ERROR",
    "DEGRADED_MEDIA_REJECTED",
    "DEGRADED_OBSERVER",
    "DEGRADED_OVERFLOW_EXHAUSTED",
    "DEGRADED_PRESENCE",
    "DEGRADED_PROGRESS",
    "DEGRADED_SPAWN_DUPLICATE",
    "DEGRADED_SPAWN_FAILED",
    "DEGRADED_SPAWN_UNAVAILABLE",
    "DEGRADED_SYNTHESIS",
    "DEGRADED_TOOL_ARGUMENTS",
    # the subagent seam (shapes owned by embodiment.subagent, re-exported so a
    # host building a seam needs one import, as with the contract shapes below)
    "NO_SPAWNS",
    "SpawnRequest",
    "SubagentCall",
    "SubagentResult",
    "SubagentFn",
    "SpawnRecord",
    "SPAWN_GRANTED",
    "SPAWN_REFUSED_ALLOWANCE",
    "SPAWN_REFUSED_BUDGET",
    "SPAWN_REFUSED_SEAM",
    "SPAWN_FAILED",
    "attenuate",
    # presence + continuity seams
    "PresenceSink",
    "OperatorInboxFn",
    "Boundary",
    "ContinuityFn",
    "BOUNDARY_ACTION",
    "BOUNDARY_COMPLETION",
    "BOUNDARY_MEMORY",
    "LOOP_BOUNDARIES",
    # driving
    "CompleteFn",
    "LoopControls",
    "LoopOutcome",
    "LoopAborted",
    "run",
    # re-exported contract shapes a host needs to build a seam
    "ModelResponse",
    "ToolCall",
    "WorkAborted",
]
