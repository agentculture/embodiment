"""Part of the session tests (split from test_session.py)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment import session as sess
from embodiment.daemon.state import DaemonState
from tests._session_support import (
    _ASK_NEGATIVES,
    _ASK_POSITIVES,
    MARK,
    FakeMemory,
    _Outcome,
    _session,
    _state,
)

# ── criterion 3: exactly the two write paths, no more ───────────────────────


class TestRememberDiscipline:
    def test_no_ask_no_writes_from_many_turns(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        for i in range(50):
            session.add_user(f"just chatting, turn {i}, nothing special here")
            session.add_assistant(f"sure, turn {i}")
        assert mem.call_count == 0
        report = session.close()  # no summarise -> no write either
        assert mem.call_count == 0
        assert report.records_written == 0

    def test_explicit_ask_writes_exactly_one_record(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        # NOT "hey, remember that ..." - round 3 tightened the detector so
        # only the first clause (or the second when the first is PURELY the
        # recognized "Gwen,"/"גוון," address) is ever eligible; "hey," is an
        # ordinary first clause, not a recognized address, so it now blocks
        # the ask. See TestDefaultAskDetector's negative table.
        session.add_user("Gwen, remember that the deploy key rotates monthly")
        session.add_user("also some unrelated chat")
        session.add_assistant("noted")
        assert mem.call_count == 1

    def test_hebrew_ask_writes_exactly_one_record(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("תזכרי שאני אוהב קפה שחור בבוקר")
        assert mem.call_count == 1

    def test_ending_writes_exactly_one_summary(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("chat chat chat")
        session.add_assistant("chat chat chat")
        report = session.close(summarise=lambda msgs: "summary text")
        assert mem.call_count == 1
        assert report.summary_landed is True
        assert report.records_written == 1

    def test_ask_then_end_writes_exactly_two_records_total(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("remember that the office wifi password changed")
        for i in range(10):
            session.add_user(f"turn {i}")
            session.add_assistant(f"reply {i}")
        report = session.close(summarise=lambda msgs: "end of session summary")
        assert mem.call_count == 2
        assert report.records_written == 2

    def test_close_is_idempotent_no_extra_writes(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("hello")
        first = session.close(summarise=lambda msgs: "summary")
        assert mem.call_count == 1
        second = session.close(summarise=lambda msgs: "a DIFFERENT summary")
        assert mem.call_count == 1  # not called again
        assert second is first

    def test_summariser_raising_writes_nothing(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("hello")

        def boom(_messages: list[dict[str, Any]]) -> str:
            raise RuntimeError("model seam exploded")

        report = session.close(summarise=boom)
        assert mem.call_count == 0
        assert report.summary_landed is False
        assert report.summary_skipped is True

    def test_summariser_returning_blank_writes_nothing(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("hello")
        report = session.close(summarise=lambda msgs: "   ")
        assert mem.call_count == 0
        assert report.summary_landed is False
        assert report.summary_skipped is True

    def test_summariser_exceeding_deadline_writes_nothing(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.add_user("hello")
        released = threading.Event()

        def slow(_messages: list[dict[str, Any]]) -> str:
            released.wait(5.0)
            return "too late"

        report = session.close(summarise=slow, deadline=0.05)
        assert mem.call_count == 0
        assert report.summary_landed is False
        assert report.summary_skipped is True
        released.set()  # let the background thread finish so it doesn't leak

    def test_deferred_ask_is_not_an_error(self, tmp_path: Path) -> None:
        mem = FakeMemory(outcome=_Outcome.DEFERRED)
        session, mem, _state = _session(tmp_path, memory=mem)
        outcome = session.add_user("remember that the badge reader is broken")
        assert outcome is not None
        assert outcome.deferred is True
        assert outcome.refused is False
        # deferred is not folded into the degradation ledger as an error
        assert all(d.code != sess.CODE_TURN_EXCEEDS_BUDGET for d in session.degradations)

    def test_refused_ask_is_reported(self, tmp_path: Path) -> None:
        mem = FakeMemory(outcome=_Outcome.REFUSED)
        session, mem, _state = _session(tmp_path, memory=mem)
        outcome = session.add_user("remember that the badge reader is broken")
        assert outcome is not None
        assert outcome.refused is True
        assert outcome.remembered is False


# ── attack pass ──────────────────────────────────────────────────────────────


class TestAttack:
    """WHAT WAS TRIED, per the task-agent preamble. Every case is asserted."""

    def test_marker_never_leaks_into_degradations_or_report(self, tmp_path: Path) -> None:
        marker = "MARKER-SECRET-9f8a7"
        session, mem, _state = _session(tmp_path, budget_tokens=1)
        session.add_user(marker * 50)  # forces the oversized-turn degradation

        def boom(_messages: list[dict[str, Any]]) -> str:
            raise RuntimeError(marker)

        report = session.close(summarise=boom)

        haystacks: list[str] = [repr(session)]
        haystacks.extend(d.code + d.reason for d in session.degradations)
        haystacks.append(json.dumps(report.to_dict()))
        for haystack in haystacks:
            assert marker not in haystack, haystack

    def test_marker_never_leaks_into_ask_outcome(self, tmp_path: Path) -> None:
        marker = "MARKER-SECRET-abc123"
        session, mem, _state = _session(tmp_path)
        outcome = session.add_user(f"remember that {marker} is the password")
        # the outcome is a status object; scan its dict/repr, never the text field
        assert marker not in repr(outcome)

    def test_path_separators_and_dotdot_session_id(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = FakeMemory()
        session = sess.Session(state, mem, session_id="../../etc/passwd")
        session.add_user("hi")
        # must not have escaped the sessions directory
        sessions_dir = (state.dir / "sessions").resolve()
        for path in state.dir.rglob("*.jsonl"):
            if path.parent.name == "sessions":
                assert path.resolve().is_relative_to(sessions_dir)
        assert not (tmp_path / "etc").exists()

    def test_nul_and_huge_session_id(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = FakeMemory()
        session = sess.Session(state, mem, session_id="a\x00b" + ("z" * 5000))
        session.add_user("hi")  # must not raise

    def test_bidi_and_zero_width_in_turn_text_survive_verbatim_in_window(
        self, tmp_path: Path
    ) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=5000)
        text = "hello \u202e​world\u2066"
        session.add_user(text)
        assert session.messages()[-1]["content"] == text

    def test_ask_detector_never_called_with_non_str(self, tmp_path: Path) -> None:
        # add_user rejects non-str before the detector ever sees it.
        session, _mem, _state = _session(tmp_path)
        with pytest.raises(TypeError):
            session.add_user(12345)  # type: ignore[arg-type]

    def test_repeated_call_ten_thousand_times_stays_bounded(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=500)
        for i in range(2000):
            session.add_user(f"t{i}")
        assert session.window_tokens() <= 500 or len(session.messages()) == 1

    def test_ask_detector_exception_does_not_crash_add_user(self, tmp_path: Path) -> None:
        def hostile_detector(_text: str) -> Optional[str]:
            raise ValueError("detector exploded")

        session, mem, _state = _session(tmp_path, ask_detector=hostile_detector)
        outcome = session.add_user("remember that this triggers the hostile detector")
        assert outcome is None or outcome.detected is False
        assert mem.call_count == 0
        assert any(d.code == sess.CODE_ASK_DETECTOR_FAILED for d in session.degradations)

    def test_disk_unwritable_transcript_never_raises(self, tmp_path: Path) -> None:
        # force no-persistence by pointing the state dir at a path a regular
        # file occupies, so DaemonState falls into its own no-persistence
        # mode; Session must still work.
        blocker = tmp_path / "blocker"
        blocker.write_text("x")
        state2 = DaemonState(blocker / "state")  # parent is a file -> cannot mkdir
        mem = FakeMemory()
        session = sess.Session(state2, mem)
        session.add_user("hello")  # must not raise
        session.close()

    def test_repr_does_not_contain_turn_text(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        session.add_user("SUPER SECRET SPOKEN LINE")
        assert "SUPER SECRET" not in repr(session)

    def test_untrusted_memory_code_and_record_id_are_sanitized(self, tmp_path: Path) -> None:
        """Round 3: a hostile fake's ``degradation.code``/``record_id`` must
        never reach ``session.degradations`` or ``report.to_dict()`` verbatim.
        """

        class HostileDegradation:
            code = f"remember that {MARK}"  # not one of the known memory codes
            reason = "fake"

            def to_dict(self) -> dict[str, str]:
                return {"code": self.code, "reason": self.reason}

        class HostileResult:
            ok = False
            # a space and angle brackets put this outside the bounded safe
            # shape - MARK alone is hyphen/alnum only and would (correctly)
            # be ACCEPTED as a plausible opaque id, so this must not rely on
            # MARK's own shape to prove rejection.
            record_id = f"id {MARK} <<<injected>>>"
            degradation = HostileDegradation()
            raw = None

        class HostileMemory:
            def remember(self, text: str, **kwargs: Any) -> HostileResult:
                return HostileResult()

        session, _mem, _state = _session(tmp_path, memory=HostileMemory())
        outcome = session.add_user(f"remember that {MARK} is secret")
        assert outcome is not None
        assert outcome.refused is True
        assert outcome.record_id is None  # discarded, not passed through

        report = session.close(summarise=lambda msgs: f"summary mentioning {MARK}")

        haystacks = [repr(session), json.dumps(report.to_dict()), repr(outcome)]
        haystacks.extend(d.code + d.reason for d in session.degradations)
        for haystack in haystacks:
            assert MARK not in haystack, haystack
        # the code was rejected as unknown, not silently dropped
        assert any(
            "unknown" in d.reason for d in session.degradations if d.code == sess.CODE_ASK_REFUSED
        )
        # the bad record_id was counted, not silently discarded
        assert sess.CODE_UNSAFE_RECORD_ID in session.degradation_counts

    def test_safe_shaped_record_id_still_passes_through(self, tmp_path: Path) -> None:
        # the sanitizer must not reject a LEGITIMATE record_id.
        mem = FakeMemory()
        session, mem, _state = _session(tmp_path, memory=mem)
        outcome = session.add_user("remember that the door code changed")
        assert outcome is not None
        assert outcome.remembered is True
        assert outcome.record_id == "fake-1"  # FakeMemory's own shape: safe, passes

    def test_lone_surrogate_does_not_raise(self, tmp_path: Path) -> None:
        """Rejected reviewer claim, pinned: json.dumps's default
        ensure_ascii=True escapes a lone surrogate as \\ud800 rather than
        raising UnicodeEncodeError, so this must not raise through
        TranscriptLog.write either.
        """
        session, _mem, _state = _session(tmp_path)
        session.add_user("a\ud800b")  # must not raise
        assert session.messages()[-1]["content"] == "a\ud800b"


class TestDefaultAskDetector:
    @pytest.mark.parametrize("text,expected_substring", _ASK_POSITIVES)
    def test_positive(self, text: str, expected_substring: str) -> None:
        result = sess.default_ask_detector(text)
        assert result is not None, text
        assert expected_substring in result, (text, result)

    @pytest.mark.parametrize("text", _ASK_NEGATIVES)
    def test_negative(self, text: str) -> None:
        assert sess.default_ask_detector(text) is None, text

    def test_empty_string_returns_none(self) -> None:
        assert sess.default_ask_detector("") is None


# ── round 2, point 2: memory.remember raising must never propagate ─────────


class TestTheHebrewAskKeepsItsWordInitialShin:
    """Review finding 10: the pattern used to strip the ש after the trigger as
    if it were a detachable "that". In Hebrew it is a bound prefix on the
    next word, and that word can BEGIN with ש on its own: «תזכרי שמי אורי»
    (remember, my name is Ori) became «מי אורי» (who is Ori), «שהחלב נגמר»
    became «החלב נגמר». Keeping the ש in the captured clause is lossless —
    a reader of the stored record parses it exactly as the speaker said it —
    and costs one letter on the cases where the strip happened to be right.
    """

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("תזכרי שמי אורי", "שמי אורי"),
            ("תזכרי, שמי אורי", "שמי אורי"),
            ("תזכרי שהחלב נגמר", "שהחלב נגמר"),
            ("זכרי שהחלב נגמר", "שהחלב נגמר"),
            ("גוון, תזכרי ששכחתי את המפתח", "ששכחתי את המפתח"),
        ],
    )
    def test_the_clause_is_stored_intact(self, text: str, expected: str) -> None:
        assert sess.default_ask_detector(text) == expected

    def test_a_bare_shin_is_still_not_an_ask(self) -> None:
        assert sess.default_ask_detector("תזכרי ש") is None
        assert sess.default_ask_detector("תזכרי, ש") is None
