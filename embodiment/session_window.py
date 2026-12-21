"""The session's window: adding turns, the token budget and the ask check.

A mixin of :class:`embodiment.session.Session`; methods moved unchanged.
"""

from __future__ import annotations

import time
from typing import Any, Iterable, Mapping, Optional

from embodiment.memory import PRIVATE
from embodiment.session_constants import (
    ACTIONS_FIELD,
    ASK_RECORD_TYPE,
    CODE_ASK_DETECTOR_FAILED,
    CODE_ASK_MEMORY_ERROR,
    CODE_ASK_REFUSED,
    CODE_REMEMBER_DEFERRED,
    CODE_TURN_EXCEEDS_BUDGET,
    DEFAULT_ADDED_BY,
    PERSONA_FIELD,
    ROLE_ASSISTANT,
    ROLE_USER,
    STARTED_BY_FIELD,
    _safe_memory_code,
)
from embodiment.session_shapes import AskOutcome, Turn, _actions_of, _started_by_of


class _SessionWindow:
    """The window methods of :class:`~embodiment.session.Session`."""

    def add_user(
        self, text: str, metadata: Optional[Mapping[str, Any]] = None
    ) -> Optional[AskOutcome]:
        """Add a user turn. Returns an :class:`AskOutcome` iff the ask detector fired.

        Writes through the transcript log unconditionally, enforces the
        window budget (oldest turns dropped first), and — as the one and
        only side effect beyond the window and the transcript — checks
        *text* for an explicit spoken "remember" ask. Never raises for a
        failure in the ask detector or in ``memory.remember``; both are
        guarded (see the module docstring).

        Raises ``TypeError`` if *text* is not a ``str``. This is a caller
        contract violation, not an environment failure, and is exactly what
        keeps "no code path writes audio bytes to disk" a structural fact
        rather than a runtime check: there is no parameter here, or anywhere
        in this module's public surface, that accepts ``bytes``.

        *metadata* is written beside the turn in the transcript log only, as for
        :meth:`add_assistant` — today, how the turn arrived (``via``, d7).
        """
        self._require_str(text)
        self._append(ROLE_USER, text, metadata=metadata)
        return self._check_ask(text)

    def add_assistant(self, text: str, metadata: Optional[Mapping[str, Any]] = None) -> None:
        """Add an assistant turn. Writes through the transcript; no ask check.

        *metadata* is written beside the turn in the transcript log and
        nowhere else: it does not enter the window, is not counted toward the
        budget, and never reaches a memory record. It exists for the daemon's
        per-turn timings and recalled-record ids (t21), which belong with the
        turn they describe rather than in a parallel file a reader has to
        join by hand.

        With :attr:`persona_id` set, the record also carries it under
        :data:`PERSONA_FIELD`, unless *metadata* already names a persona.

        Raises ``TypeError`` if *text* is not a ``str`` — see
        :meth:`add_user`.
        """
        self._require_str(text)
        if self.persona_id is not None and PERSONA_FIELD not in (metadata or {}):
            metadata = {**dict(metadata or {}), PERSONA_FIELD: self.persona_id}
        actions = _actions_of((metadata or {}).get(ACTIONS_FIELD))
        started_by = _started_by_of((metadata or {}).get(STARTED_BY_FIELD))
        self._append(
            ROLE_ASSISTANT, text, metadata=metadata, actions=actions, started_by=started_by
        )

    @property
    def previous_turn_at(self) -> Optional[float]:
        """When the message before the latest one was written (epoch seconds), or None.

        Read while a turn is being answered -- its user turn is already the latest --
        this is when the conversation last spoke before it.
        """
        return self._previous_turn_at

    def restore(
        self, turns: Iterable[tuple[Any, ...]], *, last_turn_at: Optional[float] = None
    ) -> int:
        """Load earlier turns of THIS session into the window; return how many entered.

        For continuing a conversation from its log (operator, 2026-10-24: "it's like
        we never stopped the conversation"): the turns are already in the transcript,
        so nothing is written again and no ask is checked again — the window simply
        holds them, under the same budget as any appended turn (oldest dropped
        first). Only user and assistant turns with text enter; anything else is
        skipped. Call it once, right after construction, before the first add.
        *last_turn_at* is when the restored conversation last spoke.
        """
        self._last_turn_at = last_turn_at
        entered = 0
        for entry in turns:
            # (role, text) or (role, text, actions): a log row's action labels come back too
            role, text = entry[0], entry[1]
            assistant = role == ROLE_ASSISTANT
            actions = _actions_of(entry[2]) if len(entry) > 2 and assistant else ()
            started_by = _started_by_of(entry[3]) if len(entry) > 3 and assistant else None
            if role not in (ROLE_USER, ROLE_ASSISTANT) or not isinstance(text, str):
                continue
            cost = self._turn_cost(role, text)
            if cost <= 0:
                continue
            self._turns.append(Turn(role=role, text=text, actions=actions, started_by=started_by))
            self._costs.append(cost)
            self._window_total += cost
            entered += 1
        self._enforce_budget()
        return len(self._turns) if entered else 0

    @staticmethod
    def _require_str(text: Any) -> None:
        if not isinstance(text, str):
            raise TypeError(f"turn text must be a str, got {type(text).__name__}")

    def _append(
        self,
        role: str,
        text: str,
        metadata: Optional[Mapping[str, Any]] = None,
        actions: tuple[str, ...] = (),
        started_by: Optional[str] = None,
    ) -> None:
        self.transcript.write(role, text, **dict(metadata or {}))
        self._previous_turn_at, self._last_turn_at = self._last_turn_at, time.time()
        self._turns_seen += 1
        cost = self._turn_cost(role, text)
        if cost <= 0:
            # A zero-cost turn is transcripted and counted in turns_seen
            # above, but never enters the window at all: there is nothing
            # the budget check could ever evict it FOR, so keeping it would
            # be pure unbounded accumulation with no corresponding eviction
            # pressure (round 3: 20,000 add_user("") turns measured 24.4s
            # inside one later add_assistant call under the old recompute-
            # the-whole-window-per-pop design).
            return
        self._turns.append(Turn(role=role, text=text, actions=actions, started_by=started_by))
        self._costs.append(cost)
        self._window_total += cost
        self._enforce_budget()

    def _turn_cost(self, role: str, text: str) -> int:
        """One turn's own estimated cost, via the injected counter — round 3.

        Applied to a ONE-message list holding just this turn, never the
        whole window: this is what makes :attr:`_window_total` maintainable
        incrementally in O(1) rather than recomputed over the whole window
        on every append.
        """
        try:
            return int(self._count_tokens([{"role": role, "content": text}]))
        except (TypeError, ValueError):
            return 0

    def _enforce_budget(self) -> None:
        """Drop oldest turns until the window fits, or exactly one remains.

        O(1) amortised per turn (round 3): the eviction loop below compares
        against :attr:`_window_total`, a running sum, rather than calling
        the injected counter again — see the module docstring.
        """
        while len(self._turns) > 1 and self._window_total > self._budget_tokens:
            self._turns.popleft()
            self._window_total -= self._costs.popleft()
        if len(self._turns) == 1 and self._window_total > self._budget_tokens:
            self._record_degradation(
                CODE_TURN_EXCEEDS_BUDGET,
                "a single turn's estimated size already exceeds the configured "
                f"budget of {self._budget_tokens}; kept verbatim rather than "
                "truncated",
            )

    def _check_ask(self, text: str) -> Optional[AskOutcome]:
        try:
            extracted = self._ask_detector(text)
        except Exception as exc:  # noqa: BLE001  # a hostile/buggy detector must not crash a turn
            self._record_degradation(
                CODE_ASK_DETECTOR_FAILED,
                f"ask detector raised {type(exc).__name__}; treated as no ask detected",
            )
            return None
        if not extracted:
            return None

        try:
            result = self._memory.remember(
                extracted,
                visibility=PRIVATE,
                record_type=ASK_RECORD_TYPE,
                added_by=self._added_by if self._added_by is not None else DEFAULT_ADDED_BY,
                deadline=self._remember_deadline,
            )
        # memory is duck-typed and untrusted; see docstring
        except Exception as exc:  # noqa: BLE001
            self._record_degradation(
                CODE_ASK_MEMORY_ERROR, f"memory.remember raised {type(exc).__name__}"
            )
            return AskOutcome(detected=True, refused=True, record_id=None)

        ok = bool(getattr(result, "ok", False))
        record_id = self._sanitize_record_id(getattr(result, "record_id", None))
        degradation = getattr(result, "degradation", None)
        code = getattr(degradation, "code", None)

        if ok:
            self._records_written += 1
            return AskOutcome(detected=True, remembered=True, record_id=record_id)
        if code == CODE_REMEMBER_DEFERRED:
            return AskOutcome(detected=True, deferred=True, record_id=record_id)

        self._record_degradation(
            CODE_ASK_REFUSED,
            f"an explicit ask's write was refused ({_safe_memory_code(code)})",
        )
        return AskOutcome(detected=True, refused=True, record_id=record_id)
