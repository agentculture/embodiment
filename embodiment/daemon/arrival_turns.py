"""A turn the daemon starts, and how an arrival enters a turn (D5 t17).

Spec claims c24, c32, c41, c43, c46 and c73 (culture-agents
``docs/specs/2026-12-12-d5-embodiment-integration.md``), obligation o9.

An *arrival* (the end, question or failure of a run Gwen started, or an event a workflow
relayed) reaches Gwen without the operator having spoken. Two things happen to it here:

- **It enters a turn through the one fence** (:mod:`embodiment.daemon.arrival_fence`):
  its text is untrusted and reaches a completion only as :func:`fence_arrivals` renders
  it, labelled as an arrival and never as the operator's words.
- **With no turn running, the daemon starts one** (:meth:`ArrivalTurns.tick`): ONE
  completion with no operator words, the arrivals fenced, read-only tools only
  (:data:`ARRIVAL_TURN_TOOLS`). It ends in a reply (written to the conversation and
  published, marked :data:`STARTED_BY_ARRIVAL`) or a chosen silence. An empty or failed
  completion says nothing: the never-silent fallback is for a turn somebody spoke, and
  speech nobody asked for is dropped rather than replaced by an apology.

One turn carries the arrivals of ONE conversation (the oldest waiting arrival's, so none
starves) and runs in that conversation. The operator always comes first: nothing starts
while a turn holds the conversation, any turn that takes the conversation while a
daemon-started completion runs supersedes it (its late result, reply or silence, is
dropped), and an arrival that comes during the operator's turn waits for that
conversation's next completion. The superseded completion itself is not cancelled: the
model seam has no cancel, so for a moment the gateway carries two completions. Turns
started this way are capped (:data:`MAX_ARRIVAL_TURNS` per :data:`ARRIVAL_TURN_WINDOW_S`),
and a switch
(:data:`ENV_PROACTIVE_TURNS`, off by default) turns them on. The cap, the attempts and
the urgent repeats are counted in memory: a restart starts them again.

``seen`` is the operator's (the page marks it); ``entered`` is Gwen's: an arrival that
entered a completion that answered is not fed again. Both are in the arrivals store, so
an arrival not yet read survives a restart and is picked up again by the first tick.

Pure orchestration over an injected :class:`ArrivalHost` (the daemon); never raises.
"""

from __future__ import annotations

from embodiment.daemon.arrival_fence import (  # noqa: F401
    ARRIVAL_MAX_AGE_S,
    ARRIVAL_NOTE,
    CONVERSATION_ID,
    MAX_ARRIVALS_PER_TURN,
    MAX_URGENT_REPEATS,
    STILL_WAITING_LINE,
    fence_arrivals,
)

# isort: off
from embodiment.daemon.arrival_turns_types import AGENT_HELD, ARRIVAL_IDS_FIELD  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_AGENT_SESSION  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_FAILED  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_FAULT  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_FAULT_PAUSE_S  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_NOTE  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_NO_SESSION  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_POLL_S  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_RETRY_S  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_TOOLS  # noqa: F401
from embodiment.daemon.arrival_turns_types import ARRIVAL_TURN_WINDOW_S, ArrivalHost  # noqa: F401
from embodiment.daemon.arrival_turns_types import ArrivalTurn, CAPPED, EMPTY  # noqa: F401
from embodiment.daemon.arrival_turns_types import ENV_PROACTIVE_TURNS, FAILED  # noqa: F401
from embodiment.daemon.arrival_turns_types import MAX_ARRIVAL_TURNS  # noqa: F401
from embodiment.daemon.arrival_turns_types import MAX_ARRIVAL_TURN_ATTEMPTS, NOTHING  # noqa: F401
from embodiment.daemon.arrival_turns_types import REPLIED, SILENT, SKIPPED_OFF  # noqa: F401
from embodiment.daemon.arrival_turns_types import STARTED_BY_ARRIVAL  # noqa: F401
from embodiment.daemon.arrival_turns_types import STARTED_BY_FIELD, STARTING_LEVELS  # noqa: F401
from embodiment.daemon.arrival_turns_types import SUPERSEDED, WAITING, _COUNTERS  # noqa: F401
from embodiment.daemon.arrival_turns_types import _Cap, _ENTERED, _FAULTS, _GIVEN_UP  # noqa: F401
from embodiment.daemon.arrival_turns_types import _OFF_WORDS, _ON_WORDS, _SKIPPED_OFF  # noqa: F401
from embodiment.daemon.arrival_turns_types import _STARTED, one_conversation  # noqa: F401
from embodiment.daemon.arrival_turns_types import outcome_of, proactive_switch  # noqa: F401
from embodiment.daemon.arrival_turns_types import proactive_switch_valid  # noqa: F401
from embodiment.daemon.arrival_turns_service import ArrivalTurns  # noqa: F401

# isort: on
