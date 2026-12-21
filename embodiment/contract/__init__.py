"""The embodiment data contract — the shapes the loop and the presence pump share.

Every model seam an app injects consumes a :class:`Task` and produces a
:class:`TaskResult` of the *same shape*, regardless of which model ran
underneath. That uniformity is what lets one loop be written here and imported
per host instead of reimplemented.

The types are plain dataclasses with explicit ``to_dict`` / ``from_dict`` so a
result round-trips through JSON unchanged: a host's handoff artifact is simply
``TaskResult.to_dict()`` serialized, and reloading it yields an equal object.

**Stdlib only** (constraint C1): this module imports ``uuid``, ``dataclasses``
and ``typing`` and nothing else — not at module scope, not lazily inside a
function. Nothing here imports the first consumer.

The shapes live in the sibling modules ``contract_base``, ``contract_model``,
``contract_context``, ``contract_task`` and ``contract_result`` (split by theme to keep
each file short); this module re-exports every name, so ``embodiment.contract`` stays the
one import path. The siblings obey the same stdlib-only rule and import only each other.

Provenance and the carve boundary (task t1)
-------------------------------------------
These shapes are carved from colleague ``1.52.1``'s ``colleague/contract.py``
(plus ``ToolCall`` / ``ModelResponse`` / ``WorkAborted``, which lived in its
``loop.py``), with field names, field order and serialization semantics kept at
parity so an artifact written by either package reads back in the other.

What deliberately stayed behind, because it is *policy* the host owns rather
than data the loop produces — each becomes an injection point in a later task,
never a contract member here:

* ``HookFiring`` + the ``DECISION_*`` vocabulary (the hook lifecycle arrives as
  injected callbacks; the loop task owns its record shape);
* ``CapacityDecision`` / ``capacity_warning`` / ``gates_deferred`` (fill-line
  and chain-gate policy);
* ``LintReport`` / ``CoherenceReport`` / ``TestIntegrityReport`` /
  ``AffectedTestsReport`` (pre-finish gates; the last two are not even
  expressible here — they are defined in host modules);
* ``DeepthinkCall`` + ``TaskResult.deepthink`` (the escalation record; the
  advisory *muse* seam defines its own);
* ``ChainView`` + ``TaskResult.chain`` (multi-episode dispatch accounting);
* ``SensesDirectRecord`` (a front-door classifier record) and the senses
  coordination loop's point-prefix convention — one loop ships here, so the
  second loop's naming convention has no consumer.

Fields typed by those shapes were dropped with them; every other field is kept
verbatim so a host that *does* run a git/PR handoff, a named command, or a
destination frame can still record it without a parallel schema.

Three deliberate deviations, all additive:

* ``ToolCall`` / ``ModelResponse`` gained ``to_dict`` / ``from_dict``. They
  carried none upstream because they lived in the loop module and never reached
  an artifact; here every dataclass in the contract round-trips, so a host can
  record a model turn without inventing a serializer. Their *fields* are
  unchanged.
* ``_coerce_acceptance_outcomes`` and the ``records`` / ``injections`` / ``chat``
  readers reject a non-list payload instead of iterating it. Upstream, a scalar
  where a list belonged raised ``TypeError`` mid-``from_dict`` — a latent
  contradiction of the never-raises stance those docstrings already claimed.
* ``TaskResult.memory`` is type-guarded on read like ``media`` is, so a
  malformed non-mapping payload degrades to ``None`` rather than surviving to
  crash the next ``to_dict``.
"""

from __future__ import annotations

from embodiment.contract.base import ERROR, INCOMPLETE, NO_RESULT_PRODUCED, OK, SENSES_CHAT_KINDS
from embodiment.contract.context import ContextPacket, SensesBlock, SensesRecord, SubResult
from embodiment.contract.model import ModelResponse, ToolCall, Usage, WorkStats
from embodiment.contract.result import TaskResult, WorkAborted
from embodiment.contract.task import IncompletionRecord, Step, Task

__all__ = [
    "OK",
    "ERROR",
    "INCOMPLETE",
    "NO_RESULT_PRODUCED",
    "SENSES_CHAT_KINDS",
    "ToolCall",
    "ModelResponse",
    "WorkAborted",
    "Usage",
    "WorkStats",
    "SubResult",
    "ContextPacket",
    "SensesRecord",
    "SensesBlock",
    "IncompletionRecord",
    "Step",
    "Task",
    "TaskResult",
]
