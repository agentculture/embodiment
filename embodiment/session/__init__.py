"""embodiment.session — one session's conversational state.

Task t11 of the ``realtime-embodiment-app`` plan. This module is the thing a
background voice daemon holds between spoken turns for ONE session with Gwen:
a rolling window of turns under a token budget, that session's private
transcript log, and the two ways this daemon remembers in v1 — an explicit
spoken ask, and one attributed summary written once at session end.

Built on two merged primitives, and this module owns neither of them
---------------------------------------------------------------------
* :meth:`embodiment.daemon.state.DaemonState.open_transcript` (task t4) gives
  a private, 0600, size-bounded, per-session JSONL log that rejects an unsafe
  session id rather than trusting it as a filename. This module calls it
  exactly once, at construction, and writes every turn through the returned
  :class:`~embodiment.daemon.state.TranscriptLog` — never anything else.
* :class:`embodiment.memory.RoomMemory` (task t10) is the deadline-bounded,
  private-by-default write/recall seam to eidetic. This module never
  constructs one and never closes one: :meth:`Session.close` explicitly does
  NOT call ``RoomMemory.close`` — the daemon owns that object's lifecycle
  across every session it hosts, not any one session. ``memory`` is
  duck-typed (a real ``RoomMemory`` or a test double) and is treated as
  UNTRUSTED: every call to ``memory.remember`` is guarded, because
  ``RoomMemory`` itself promises never to raise but this module's own
  contract — "never raises" — must hold even when handed something that
  breaks that promise (round 2 finding: an unguarded call let a raising
  ``remember`` propagate out of both ``add_user`` and ``close``).

Session ids are daemon-generated, never client-supplied
---------------------------------------------------------
:func:`generate_session_id` uses :func:`secrets.token_hex`. t4's module
docstring is explicit that a valid session id is used **verbatim** as a
filename, so this module never accepts an id from a network client directly —
the daemon generates one (or a test supplies a fixed one) and hands it here.
Even so, an id reaching this module is not assumed safe a second time:
:meth:`Session.__repr__` and every report field that carries the id restrict
it to the same conservative charset :mod:`embodiment.daemon.state` accepts,
falling back to a hash, because a session id handed to a *test* — or a future
caller that gets this wrong — is exactly the kind of input t4's own module
docstring calls adversarial. The filename-safety question itself is
:mod:`embodiment.daemon.state`'s job and is not repeated here.

The window: a rolling budget, never a truncation
--------------------------------------------------
:meth:`Session.add_user` / :meth:`Session.add_assistant` append a turn, write
it through the transcript log unconditionally, and then enforce the token
budget by dropping the OLDEST turns first — never by rewriting or truncating
a kept turn's text. That is the verbatim invariant applied to the window
(criterion 1): a turn that survives the drop is byte-identical to what the
caller passed in. A single turn whose own size already exceeds the whole
budget is a case this module decides rather than crashes on: it is kept
(there is nothing smaller to keep instead) and recorded as
:data:`CODE_TURN_EXCEEDS_BUDGET` — a degradation, not an error, per
constraint C3.

**Round 3 measured the enforcement itself as the cost.** The prior
implementation recomputed the injected counter over the WHOLE window on every
pop, making each append O(window size); an independent probe measured 20,000
empty (`add_user("")`) turns followed by one 15 kB turn costing 24.4 seconds
inside a single :meth:`add_assistant` call, because empty turns estimate 0
tokens and so never trigger eviction — they simply accumulate, each one
paying an ever-larger O(n) rescan. Two changes fix it together:

* A turn's own cost is estimated ONCE, via the injected counter applied to
  that turn ALONE (never the whole window), and a running total
  (:attr:`Session._window_total`) is maintained incrementally — incremented
  on append, decremented on eviction — so :meth:`Session._enforce_budget` is
  O(1) amortised per turn rather than O(window size). This is an
  approximation of calling the counter once over the whole window (the two
  can differ slightly for a counter that applies any whole-list overhead),
  traded deliberately for bounded cost per turn.
* A turn whose own estimated cost is exactly zero is written to the
  transcript and counted in :attr:`Session.turns_seen` as always, but is
  never appended to the window at all — there would be nothing for the
  budget check to ever evict it *for*, so leaving it in the window is pure
  unbounded accumulation with no corresponding pressure to remove it.

The default counter, and its honestly-stated error
------------------------------------------------------
:func:`embodiment.context.count_tokens_chars` is reused rather than
reinvented — it is the same chars/4 heuristic the rest of this package's loop
already budgets against, with the same known bias: a byte-level BPE tokenizer
typically spends MORE tokens per character on Hebrew (and other non-Latin
scripts) than on English, because Hebrew's UTF-8 encoding is 2 bytes/character
against Latin's 1, and most tokenizer vocabularies were built mostly from
Latin-script text. A chars/4 estimate therefore UNDER-counts a Hebrew turn's
true token cost relative to an English one of the same character length — the
window may hold more Hebrew text than its real token budget allows before an
engine's own hard limit is hit. This module does not correct for that; a host
that needs an exact bound passes its own *count_tokens* (the engine's
``/tokenize`` endpoint, for instance) through the injectable seam.

Remembering: two write paths, and only two
----------------------------------------------
1. **Explicit ask** — :func:`default_ask_detector` is a small, stated
   heuristic (NOT a model call) for Hebrew and English IMPERATIVES only. Round
   2 measured it firing on plain speech about remembering — "I don't remember
   that he ever called me back", "do you remember that film we saw" — because
   the earlier version matched the trigger phrase anywhere in the text. It now
   requires the trigger to open the utterance or a clause (after an optional
   address like "גוון," / "Gwen,"), refuses a clause opening with a negation
   or question word ("don't", "do you", "did you", "I", "לא", "האם", "את"),
   and refuses outright when the whole utterance ends in "?" — a question is
   never an ask, however it is phrased. This trades toward MORE false
   negatives on purpose: a missed ask costs the user a repeat; a false
   positive silently stores speech nobody asked to keep. Documented false
   negatives (see the detector's own docstring) grew accordingly. When it
   fires on :meth:`Session.add_user`, ``memory.remember`` is called exactly
   ONCE with the extracted text, and all three of its outcomes are handled
   and returned to the caller as an :class:`AskOutcome`: confirmed, deferred
   (NOT an error — the write is still running and will land), and refused (a
   degradation, since the text was definitively not stored — including when
   ``memory.remember`` itself raised).
2. **End-of-session summary** — :meth:`Session.close` takes an injected
   ``summarise(messages) -> str`` callable, runs it under a caller-set
   deadline, and writes exactly ONE attributed record through
   ``memory.remember`` when — and only when — it returns non-blank speakable
   text within that deadline. If ``summarise`` raises, returns blank,
   overruns the deadline, or ``memory.remember`` itself raises, this module
   writes NOTHING: a bad or absent summary is a worse record than no record.
   **The summary only ever covers the current WINDOW**, never the whole
   session — the window is whatever fits the token budget at close time, and
   old turns may already have been dropped. The written record's own
   ``metadata`` therefore carries both ``turns_seen`` (the session's whole
   life) and ``turns_summarised`` (what the window held when ``summarise``
   was actually called), and :class:`SessionCloseReport` carries both too, so
   neither a downstream reader nor the record itself can be misread as "a
   summary of the whole session" when it is not.

No third path exists. ``tests/test_session.py``'s
``TestRememberDiscipline`` proves the call count directly with a counting
fake ``RoomMemory``, across a session with many turns and no ask, with an
ask, with a summary, and with both.

Three more sections of this module's contract moved with the code they describe,
unchanged: "Degradations are bounded, deduped, and counted" and "Privacy of
records, reports and ``repr``" are in :mod:`embodiment.session.view`;
"``close()`` never raises, and never gets stuck without a report" and "Threading"
are in :mod:`embodiment.session.close`.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Optional

from embodiment.context import count_tokens_chars
from embodiment.daemon.state import DaemonState, TranscriptLog
from embodiment.session.ask import default_ask_detector
from embodiment.session.close import _SessionClose
from embodiment.session.constants import (
    ACTIONS_FIELD,
    ASK_RECORD_TYPE,
    CODE_ASK_DETECTOR_FAILED,
    CODE_ASK_MEMORY_ERROR,
    CODE_ASK_REFUSED,
    CODE_CLOSE_ERROR,
    CODE_REMEMBER_DEFERRED,
    CODE_SUMMARY_BLANK,
    CODE_SUMMARY_ERROR,
    CODE_SUMMARY_INVALID_DEADLINE,
    CODE_SUMMARY_MEMORY_ERROR,
    CODE_SUMMARY_NOT_PROVIDED,
    CODE_SUMMARY_TIMEOUT,
    CODE_SUMMARY_WRITE_REFUSED,
    CODE_TURN_EXCEEDS_BUDGET,
    CODE_UNSAFE_RECORD_ID,
    DEFAULT_ADDED_BY,
    DEFAULT_REMEMBER_DEADLINE,
    DEFAULT_SUMMARY_DEADLINE,
    DEFAULT_WINDOW_BUDGET_TOKENS,
    PERSONA_FIELD,
    ROLE_ASSISTANT,
    ROLE_USER,
    STARTED_BY_FIELD,
    SUMMARY_RECORD_TYPE,
    generate_session_id,
)
from embodiment.session.shapes import (
    AskDetector,
    AskOutcome,
    SessionCloseReport,
    SessionDegradation,
    TokenCounter,
    Turn,
)
from embodiment.session.view import _SessionView
from embodiment.session.window import _SessionWindow

__all__ = [
    "ACTIONS_FIELD",
    "STARTED_BY_FIELD",
    "ROLE_USER",
    "ROLE_ASSISTANT",
    "PERSONA_FIELD",
    "DEFAULT_WINDOW_BUDGET_TOKENS",
    "DEFAULT_SUMMARY_DEADLINE",
    "DEFAULT_REMEMBER_DEADLINE",
    "ASK_RECORD_TYPE",
    "SUMMARY_RECORD_TYPE",
    "DEFAULT_ADDED_BY",
    "CODE_REMEMBER_DEFERRED",
    "CODE_TURN_EXCEEDS_BUDGET",
    "CODE_ASK_DETECTOR_FAILED",
    "CODE_ASK_REFUSED",
    "CODE_ASK_MEMORY_ERROR",
    "CODE_SUMMARY_ERROR",
    "CODE_SUMMARY_BLANK",
    "CODE_SUMMARY_TIMEOUT",
    "CODE_SUMMARY_NOT_PROVIDED",
    "CODE_SUMMARY_WRITE_REFUSED",
    "CODE_SUMMARY_MEMORY_ERROR",
    "CODE_SUMMARY_INVALID_DEADLINE",
    "CODE_CLOSE_ERROR",
    "CODE_UNSAFE_RECORD_ID",
    "Turn",
    "SessionDegradation",
    "AskOutcome",
    "SessionCloseReport",
    "Session",
    "generate_session_id",
    "default_ask_detector",
]


# ── the session itself ────────────────────────────────────────────────────────


class Session(_SessionView, _SessionWindow, _SessionClose):
    """Conversational state for ONE session with Gwen. Not thread-safe.

    Args:
        state: the daemon's :class:`~embodiment.daemon.state.DaemonState`.
            :meth:`~embodiment.daemon.state.DaemonState.open_transcript` is
            called exactly once, at construction, with *session_id*.
        memory: a :class:`~embodiment.memory.RoomMemory` (or, in tests,
            anything duck-typed to its ``remember`` signature). This object
            is NOT owned by the session: :meth:`close` never closes it. Every
            call into it is guarded — see the module docstring.
        session_id: normally omitted — a fresh id is generated with
            :func:`generate_session_id`. Accepting one explicitly exists for
            tests and daemon-side resumption, never for a value taken
            directly from a network client (see the module docstring).
        budget_tokens: the window's token budget. See
            :data:`DEFAULT_WINDOW_BUDGET_TOKENS`.
        count_tokens: an injectable counter over the whole window (the same
            shape as :func:`embodiment.context.count_tokens_chars`, which is
            the default). See the module docstring for its stated bias.
        ask_detector: an injectable ``(text) -> Optional[str]``. Defaults to
            :func:`default_ask_detector`.
        added_by: attribution for every record this session writes. Defaults
            to :data:`DEFAULT_ADDED_BY` (``"gwen"``) when not given.
        transcript_max_bytes: forwarded to
            :meth:`~embodiment.daemon.state.DaemonState.open_transcript`.
        remember_deadline: forwarded to every ``memory.remember`` call this
            session makes (the explicit ask; the end-of-session write uses
            the same deadline for its own store confirmation).
        persona_id: the persona this conversation speaks as (a persona id, see
            :mod:`embodiment.personas`), or ``None``. When set, every assistant
            turn's transcript record carries it under :data:`PERSONA_FIELD`
            unless the caller's metadata already names one (a turn's snapshot
            wins). It is the attribute :attr:`persona_id`, settable later.
    """

    def __init__(
        self,
        state: DaemonState,
        memory: Any,
        *,
        session_id: Optional[str] = None,
        budget_tokens: int = DEFAULT_WINDOW_BUDGET_TOKENS,
        count_tokens: Optional[TokenCounter] = None,
        ask_detector: Optional[AskDetector] = None,
        added_by: Optional[str] = None,
        transcript_max_bytes: Optional[int] = None,
        remember_deadline: float = DEFAULT_REMEMBER_DEADLINE,
        persona_id: Optional[str] = None,
    ) -> None:
        self.session_id = session_id if session_id is not None else generate_session_id()
        self.persona_id: Optional[str] = persona_id
        self._memory = memory
        self._budget_tokens = max(0, int(budget_tokens))
        self._count_tokens: TokenCounter = count_tokens or count_tokens_chars
        self._ask_detector: AskDetector = ask_detector or default_ask_detector
        self._added_by = added_by
        self._remember_deadline = remember_deadline

        self.transcript: TranscriptLog = state.open_transcript(
            self.session_id, max_bytes=transcript_max_bytes
        )

        self._turns: deque[Turn] = deque()
        #: Each turn's own estimated cost, in lockstep with ``self._turns``
        #: (index i's cost belongs to turn i) — round 3: kept so eviction can
        #: subtract in O(1) rather than re-running the injected counter over
        #: the whole window.
        self._costs: deque[int] = deque()
        #: The running sum of ``self._costs`` — round 3's O(1) amortised
        #: replacement for recomputing ``count_tokens(messages())`` on every
        #: enforcement check. See the module docstring.
        self._window_total = 0
        self._turns_seen = 0
        #: Wall times of the latest turn and the one before it, so a prompt can say
        #: how long it has been since the previous message (operator, 2026-10-24).
        self._last_turn_at: Optional[float] = None
        self._previous_turn_at: Optional[float] = None
        self._records_written = 0
        self._degradations: list[SessionDegradation] = []
        self._degradation_seen_codes: set[str] = set()
        self._degradation_counts: dict[str, int] = {}
        self._degradations_dropped = 0
        self._closed = False
        self._close_report: Optional[SessionCloseReport] = None

    # -- introspection ------------------------------------------------------

    # -- degradations: bounded, deduped, counted -----------------------------

    # -- the window -----------------------------------------------------------

    # -- the explicit ask -----------------------------------------------------

    # -- end of session ---------------------------------------------------------
