"""Shared fakes and helpers of the session tests (split from test_session.py)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from embodiment import session as sess
from embodiment.daemon.state import DaemonState

MARK = "MARKER-SECRET-9f8a7"


# ── a counting, outcome-scriptable fake RoomMemory ─────────────────────────


class _Outcome:
    CONFIRMED = "confirmed"
    DEFERRED = "deferred"
    REFUSED = "refused"


class _FakeDegradation:
    def __init__(self, code: str) -> None:
        self.code = code
        self.reason = "fake"

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


class _FakeRememberResult:
    def __init__(self, ok: bool, record_id: Optional[str], degradation: Any = None) -> None:
        self.ok = ok
        self.record_id = record_id
        self.degradation = degradation
        self.raw = None


class FakeMemory:
    """Counts every ``remember`` call and scripts its outcome.

    ``calls`` holds ``(text, kwargs)`` for every invocation — used both to
    prove the call COUNT (criterion 3) and to prove no turn text ever leaks
    into a degradation (the privacy sweep imports this list directly, never
    through a record/report surface).
    """

    def __init__(self, outcome: str = _Outcome.CONFIRMED) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.outcome = outcome
        self._n = 0

    def remember(self, text: str, **kwargs: Any) -> _FakeRememberResult:
        self._n += 1
        self.calls.append((text, kwargs))
        record_id = f"fake-{self._n}"
        if self.outcome == _Outcome.CONFIRMED:
            return _FakeRememberResult(True, record_id)
        if self.outcome == _Outcome.DEFERRED:
            return _FakeRememberResult(
                False, record_id, _FakeDegradation(sess.CODE_REMEMBER_DEFERRED)
            )
        return _FakeRememberResult(False, record_id, _FakeDegradation("memory-saturated"))

    @property
    def call_count(self) -> int:
        return len(self.calls)


class RaisingMemory:
    """A ``memory`` whose ``remember`` always raises. ``RoomMemory`` itself
    promises never to; this simulates a duck-typed host object that breaks
    that promise, which round 2 found ``Session`` did not defend against.
    """

    def __init__(self, message: str = "store exploded") -> None:
        self.message = message
        self.calls = 0

    def remember(self, text: str, **kwargs: Any) -> Any:
        self.calls += 1
        raise RuntimeError(self.message)


def _state(tmp_path: Path) -> DaemonState:
    return DaemonState(tmp_path / "state")


def _session(
    tmp_path: Path,
    memory: Optional[FakeMemory] = None,
    **kwargs: Any,
) -> tuple[sess.Session, FakeMemory, DaemonState]:
    state = _state(tmp_path)
    mem = memory if memory is not None else FakeMemory()
    session = sess.Session(state, mem, **kwargs)
    return session, mem, state


# ── ask detector, standalone (round 2+3: table-driven, positives AND negatives) ─

# (text, expected_substring_or_None). A substring, not an exact match, for
# the Hebrew positives — the interesting fact is WHAT survived the clause/
# address stripping, not the exact whitespace.
_ASK_POSITIVES: tuple[tuple[str, str], ...] = (
    ("remember that milk is in the fridge", "milk is in the fridge"),
    ("Gwen, remember that milk is in the fridge", "milk is in the fridge"),
    ("Gwen remember that milk is in the fridge", "milk is in the fridge"),
    ("תזכרי שהפגישה נדחתה ליום שלישי", "הפגישה"),
    ("גוון, תזכרי שהפגישה עם דני ביום שלישי בשמונה", "הפגישה"),
    ("תזכרי שאני אוהב קפה שחור בבוקר", "קפה"),
    # round 3: reported speech is a DOCUMENTED, ACCEPTED false positive, not
    # a bug — telling a command from a quotation needs understanding the
    # sentence, which this regex heuristic does not attempt. Kept here as a
    # positive ON PURPOSE so a future "fix" doesn't break it by accident
    # without noticing this is the intentional case.
    ("remember that we won, he said, and it was 1998", "we won"),
)


_ASK_NEGATIVES: tuple[str, ...] = (
    "",
    "what's the weather like today",
    "don't forget the milk",  # documented false negative
    # the three round-2 measured false positives, verbatim:
    "I don't remember that he ever called me back",
    "do you remember that film we saw",
    "אני לא בטוח, תזכרי שאמרתי משהו?",
    # additional negation/question frames the same rule must reject:
    "did you remember that we need milk",
    "can you remember that",
    "could you remember that the door is unlocked",
    # a trigger present, but the WHOLE utterance is a question:
    "remember that milk is in the fridge?",
    "תזכרי שהפגישה ביום שלישי?",
    # the three round-3 measured false positives, verbatim (the third is a
    # DUPLICATE of a round-2 case, re-asserted here since it is exactly the
    # "'?' anywhere, not just at the end" rule this round tightened):
    "remember that the milk is gone? sorry, wrong chat",
    "don't you see, remember that we're all in this together",
    # round 3: a filler word before the trigger that is NOT the recognized
    # address is now a false negative on purpose (tightened deliberately;
    # only the first clause, or the second when the first is PURELY "Gwen,"/
    # "גוון,", is ever eligible):
    "hey, remember that the deploy key rotates monthly",
)
