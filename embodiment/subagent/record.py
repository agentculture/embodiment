"""The spawn outcomes and the spawn record of :mod:`embodiment.subagent`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

# ── the parent's accounting ───────────────────────────────────────────────────

#: A child was minted and the seam ran it.
SPAWN_GRANTED = "granted"


#: The parent's allowance was spent. **The bound working, not a failure** — so
#: this records no degradation, for the same reason a ``budget`` exit records
#: none: a ledger that reports the design working claims breakage that did not
#: happen (see :mod:`embodiment.ledger`'s "degradation is not incompletion").
SPAWN_REFUSED_ALLOWANCE = "refused-allowance"


#: No model turns were left in the parent's budget to lend. Also the bound
#: working, and also not a degradation.
SPAWN_REFUSED_BUDGET = "refused-budget"


#: A spawn was requested and no seam ran it — either no ``SubagentFn`` was
#: injected, or the injected one returned ``None``. This one IS recorded as a
#: degradation: the acting model asked for help and silently got none.
SPAWN_REFUSED_SEAM = "refused-seam"


#: The injected seam raised, returned something unusable, or overspent its
#: grant. Recorded as a degradation.
SPAWN_FAILED = "failed"


#: Every way a spawn attempt can end.
SPAWN_OUTCOMES = (
    SPAWN_GRANTED,
    SPAWN_REFUSED_ALLOWANCE,
    SPAWN_REFUSED_BUDGET,
    SPAWN_REFUSED_SEAM,
    SPAWN_FAILED,
)


#: The outcomes in which no child ran.
SPAWN_REFUSALS = (
    SPAWN_REFUSED_ALLOWANCE,
    SPAWN_REFUSED_BUDGET,
    SPAWN_REFUSED_SEAM,
    SPAWN_FAILED,
)


@dataclass(frozen=True)
class SpawnRecord:
    """One spawn attempt, granted or refused — the parent's own accounting.

    Rides :attr:`embodiment.loop.LoopOutcome.spawns`, beside the hook firings
    and the degradation ledger, because it is the loop's record of its own
    conduct rather than part of the artifact shape every seam shares.

    ``allowance_requested`` is kept next to ``allowance_granted`` on purpose: a
    narrowing is visible in the record rather than inferable from its absence,
    so "the host asked for more than it got" is a thing an operator can read.
    """

    outcome: str
    tool: str = ""
    step_index: int = 0
    parent_task_id: str = ""
    child_task_id: Optional[str] = None
    role: Optional[str] = None
    allowance_requested: Optional[int] = None
    allowance_granted: Optional[int] = None
    steps_granted: Optional[int] = None
    model_turns: int = 0
    exit_reason: str = ""
    reason: str = ""
    degradations: tuple[Any, ...] = ()
    """The child's own degradation records, verbatim. Task t10's ledger lane
    reads these and attributes them to ``child_task_id``; nothing else does."""

    @property
    def granted(self) -> bool:
        return self.outcome == SPAWN_GRANTED

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready. Absent numbers are OMITTED, never emitted as zeros —
        ``allowance_granted`` of ``0`` is a real grant of no further spawns and
        must not read the same as "never granted".

        :attr:`degradations` is deliberately absent: those are another lane's
        records in another lane's shape, and serialising them is that lane's
        own ``to_dict``'s job, never this one's (the same rule
        :attr:`embodiment.ledger.LedgerRecord.original` follows).

        :attr:`child_task_id` is ALWAYS present in the dict (``None`` when
        unset) so a consumer can rely on the key existing — the asymmetry
        found by an independent review of task t9.
        """
        data: dict[str, Any] = {
            "outcome": self.outcome,
            "tool": self.tool,
            "step_index": self.step_index,
            "parent_task_id": self.parent_task_id,
            "model_turns": self.model_turns,
            "child_task_id": self.child_task_id,
        }
        for name in (
            "role",
            "allowance_requested",
            "allowance_granted",
            "steps_granted",
        ):
            value = getattr(self, name)
            if value is not None:
                data[name] = value
        for name in ("exit_reason", "reason"):
            value = getattr(self, name)
            if value:
                data[name] = value
        return data
