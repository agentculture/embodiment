"""The session's introspection, degradation bookkeeping and record-id screening.

A mixin of :class:`embodiment.session.Session`; methods moved unchanged. The module
docstring sections below moved here with the code they describe.

Degradations are bounded, deduped, and counted
-----------------------------------------------
Round 2 measured 20,000 essentially-identical
:data:`CODE_TURN_EXCEEDS_BUDGET` records from 20,000 oversized turns — an
unbounded list in a daemon session that can run for days. Every degradation
now goes through :meth:`Session._record_degradation`, which keeps at most ONE
representative :class:`SessionDegradation` per distinct code (the first
occurrence — later ones are noise, not new information) while still counting
every occurrence on :attr:`Session.degradation_counts`. The representative
list itself is additionally capped at :data:`_MAX_DEGRADATIONS` entries as a
defensive bound against a runaway *new* code (this module's own vocabulary is
small and fixed, so that cap should never bind in practice); anything that
would exceed it is counted on :attr:`Session.degradations_dropped` rather than
silently discarded — constraint C3 applies to this module's own bookkeeping,
not only to the seams below it.

Privacy of records, reports and ``repr``
------------------------------------------
Every degradation this module records, and every field of
:class:`SessionCloseReport` and :class:`AskOutcome`, carries a CODE and a
COUNT — never a turn's text, never the extracted "thing to remember", never a
summariser's or a memory seam's exception message beyond its type name.
``repr(session)`` is likewise text-free. ``tests/test_session.py``'s
``TestAttack`` plants a marker string in a turn (and in a raising
summariser's and a raising memory's exception message) and scans every
surface this module exposes for it.

**Round 3 found the sweep above was not exhaustive.** ``memory`` is
duck-typed and untrusted (see above), and two more fields of its
``RememberResult`` were being rendered or passed through unchecked: the
refusal ``reason`` interpolated ``result.degradation.code`` directly, and
every :class:`AskOutcome` passed ``result.record_id`` straight through. A
fake whose ``degradation.code`` or ``record_id`` carried an attacker string
landed it in :attr:`Session.degradations` and :meth:`SessionCloseReport.to_dict`
respectively. Both are now filtered: :func:`_safe_memory_code` accepts a
``code`` only if it is one of the FIVE codes a real
:class:`~embodiment.memory.RoomMemory` write can actually return (imported
directly from :mod:`embodiment.memory` / :mod:`embodiment.continuity` rather
than hand-copied, so a rename cannot silently widen or narrow the allow-list)
and renders anything else as the literal string ``"unknown"``;
:meth:`Session._sanitize_record_id` accepts a ``record_id`` only if it
matches a bounded, conservative shape and otherwise discards it (returning
``None``) and records a counted, text-free degradation.

"""

from __future__ import annotations

from typing import Any, Optional

from embodiment.session_constants import (
    _MAX_DEGRADATIONS,
    _MAX_REASON_LEN,
    _SAFE_RECORD_ID_RE,
    CODE_UNSAFE_RECORD_ID,
    _safe_id_for_report,
)
from embodiment.session_shapes import SessionDegradation, _message


class _SessionView:
    """The introspection and bookkeeping methods of :class:`~embodiment.session.Session`."""

    @property
    def degradations(self) -> tuple[SessionDegradation, ...]:
        """At most one representative entry per distinct code. See
        :attr:`degradation_counts` for how many times each actually fired.
        """
        return tuple(self._degradations)

    @property
    def degradation_counts(self) -> dict[str, int]:
        """How many times each degradation code has fired, ever."""
        return dict(self._degradation_counts)

    @property
    def degradations_dropped(self) -> int:
        """Distinct NEW codes beyond :data:`_MAX_DEGRADATIONS` that could not
        get a representative slot. Expected to stay ``0`` given this module's
        small, fixed vocabulary; see the module docstring.
        """
        return self._degradations_dropped

    @property
    def turns_seen(self) -> int:
        """Every turn ever added, including ones since dropped from the window."""
        return self._turns_seen

    @property
    def closed(self) -> bool:
        return self._closed

    def messages(self) -> list[dict[str, Any]]:
        """What a turn should see: the current window, oldest first.

        Plain ``{"role": ..., "content": ...}`` dicts, plus :data:`ACTIONS_FIELD` on an
        assistant turn that did something (its labels, never its text) — the shape
        :func:`embodiment.context.count_tokens_chars` (and this module's own
        default counter) already reads. Text is exactly what was added;
        nothing here is ever rewritten.
        """
        return [_message(t) for t in self._turns]

    def window_tokens(self) -> int:
        """The current window's estimated token cost.

        The running total (:attr:`_window_total`), NOT a fresh call to the
        injected counter over the whole window — see the module docstring's
        round-3 "O(1) amortised" note. It is the SUM of each kept turn's own
        individually-estimated cost, which can differ slightly from calling
        the counter once over the whole window if that counter applies any
        whole-list overhead of its own; :func:`embodiment.context.count_tokens_chars`
        (the default) does not.
        """
        return self._window_total

    def __repr__(self) -> str:
        return (
            f"Session(id={_safe_id_for_report(self.session_id)!r}, "
            f"turns_in_window={len(self._turns)}, turns_seen={self._turns_seen}, "
            f"closed={self._closed})"
        )

    def _record_degradation(self, code: str, reason: str) -> None:
        """Record one occurrence of *code*. Keeps at most one entry per code.

        See "Degradations are bounded, deduped, and counted" in the module
        docstring. ``reason`` must never carry turn text or a seam's raw
        exception message — every call site in this module already honours
        that; this method does not itself sanitize *reason*.
        """
        self._degradation_counts[code] = self._degradation_counts.get(code, 0) + 1
        if code in self._degradation_seen_codes:
            return
        if len(self._degradations) >= _MAX_DEGRADATIONS:
            self._degradations_dropped += 1
            return
        self._degradation_seen_codes.add(code)
        self._degradations.append(SessionDegradation(code, reason[:_MAX_REASON_LEN]))

    def _sanitize_record_id(self, record_id: Any) -> Optional[str]:
        """*record_id* if it matches :data:`_SAFE_RECORD_ID_RE`, else ``None``.

        ``record_id`` comes from a duck-typed, untrusted ``memory`` result
        (see the module docstring's "Privacy" section) and was previously
        passed straight through onto :class:`AskOutcome`, which a caller may
        log or serialize — a hostile fake's ``record_id`` landed arbitrary
        text there (round 3 finding). A rejection is recorded (counted, via
        :meth:`_record_degradation`, so it is not itself a silent drop) but
        never carries the rejected value.
        """
        if isinstance(record_id, str) and _SAFE_RECORD_ID_RE.match(record_id):
            return record_id
        if record_id is not None:
            self._record_degradation(
                CODE_UNSAFE_RECORD_ID,
                "memory.remember returned a record_id outside the expected safe "
                "shape; discarded rather than passed through",
            )
        return None
