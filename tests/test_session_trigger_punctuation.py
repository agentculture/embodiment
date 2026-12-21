"""Part of the session tests (split from test_session.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from embodiment import session as sess
from tests._session_support import MARK, RaisingMemory, _session, _state


class TestTriggerPunctuation:
    """A transcriber's comma between the trigger and its ש (t15 round 6).

    Measured on the rig: the operator opened with «תזכרי ש…» several times and
    whisper wrote one of them with a comma. Both are the same breath and the
    same ask, and without this the comma made the trigger a clause of its own
    — leaving «תזכרי» alone as the only eligible clause, matching nothing.

    Added from ``realtime/t15`` with the coordinator's go-ahead; the module is
    t11's and everything else about the detector is unchanged.
    """

    @pytest.mark.parametrize(
        "text",
        [
            "תזכרי שהחלב נגמר",
            "תזכרי, שהחלב נגמר",
            "תזכרי , שהחלב נגמר",
            "תזכרי. שהחלב נגמר",
            "גוון, תזכרי, שהחלב נגמר",
            "זכרי, שהחלב נגמר",
        ],
    )
    def test_the_same_ask_however_it_is_punctuated(self, text: str) -> None:
        # Was «החלב נגמר» until review finding 10: the ש is part of the
        # clause, not a separable "that", so it is kept (see
        # TestTheHebrewAskKeepsItsWordInitialShin).
        assert sess.default_ask_detector(text) == "שהחלב נגמר"

    @pytest.mark.parametrize(
        "text",
        [
            "לא תזכרי, שהחלב נגמר",
            "אל תזכרי, שהחלב נגמר",
            "תזכרי, מה קרה",
            "תזכרי, ש",
            "האם תזכרי, שהחלב נגמר?",
        ],
    )
    def test_what_it_must_not_make_eligible(self, text: str) -> None:
        assert sess.default_ask_detector(text) is None

    def test_it_cannot_join_two_unrelated_clauses(self) -> None:
        """The narrowness is the point: only trigger-then-ש is rewritten."""
        assert sess.default_ask_detector("בוקר טוב, שמח לראות אותך") is None
        assert sess.default_ask_detector("תודה, שבאת") is None


class TestMemoryRaises:
    def test_add_user_returns_refused_outcome_not_an_exception(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = RaisingMemory(f"store exploded while writing {MARK}")
        session = sess.Session(state, mem)
        outcome = session.add_user(f"remember that {MARK} is secret")  # must not raise
        assert outcome is not None
        assert outcome.detected is True
        assert outcome.refused is True
        assert outcome.remembered is False
        assert mem.calls == 1
        assert any(d.code == sess.CODE_ASK_MEMORY_ERROR for d in session.degradations)

    def test_close_returns_a_report_not_an_exception(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = RaisingMemory()
        session = sess.Session(state, mem)
        session.add_user("hello")
        report = session.close(summarise=lambda msgs: "a fine summary")  # must not raise
        assert report.summary_landed is False
        assert report.summary_skip_reason == sess.CODE_SUMMARY_MEMORY_ERROR

    def test_second_close_after_memory_raised_returns_same_report(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = RaisingMemory()
        session = sess.Session(state, mem)
        session.add_user("hello")
        first = session.close(summarise=lambda msgs: "a fine summary")
        second = session.close()  # must not raise (AssertionError, round 2's bug)
        assert second is first

    def test_no_exception_text_leaks_anywhere(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = RaisingMemory(f"boom: {MARK}")
        session = sess.Session(state, mem)
        session.add_user(f"remember that {MARK} matters")
        report = session.close(summarise=lambda msgs: f"summary mentioning {MARK}")
        haystacks = [repr(session), json.dumps(report.to_dict())]
        haystacks.extend(d.code + d.reason for d in session.degradations)
        for haystack in haystacks:
            assert MARK not in haystack, haystack


# ── round 2, point 3: degradations are bounded, deduped, and counted ───────


class TestBoundedDegradations:
    def test_deduped_to_one_representative_with_an_accurate_count(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=1)
        for _ in range(500):
            session.add_assistant("x" * 50)  # each is, alone, over budget=1
        assert len(session.degradations) == 1
        assert session.degradation_counts[sess.CODE_TURN_EXCEEDS_BUDGET] == 500
        assert session.degradations_dropped == 0

    def test_close_report_carries_the_same_counts(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=1)
        for _ in range(37):
            session.add_assistant("x" * 50)
        report = session.close()
        assert len(report.degradations) == 1
        assert report.degradation_counts[sess.CODE_TURN_EXCEEDS_BUDGET] == 37
        assert report.degradations_dropped == 0

    def test_distinct_codes_each_get_a_representative(self, tmp_path: Path) -> None:
        mem = RaisingMemory()
        session, mem, _state = _session(tmp_path, memory=mem, budget_tokens=1)
        session.add_assistant("x" * 50)  # CODE_TURN_EXCEEDS_BUDGET
        session.add_user(f"remember that {MARK}")  # CODE_ASK_MEMORY_ERROR
        codes = {d.code for d in session.degradations}
        assert sess.CODE_TURN_EXCEEDS_BUDGET in codes
        assert sess.CODE_ASK_MEMORY_ERROR in codes


# ── round 2, point 4: the summary is honest about what it saw ──────────────


class TestSummaryHonesty:
    def test_report_distinguishes_seen_from_summarised(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=30)
        for i in range(50):
            session.add_user(f"turn number {i} with some words in it")
        report = session.close(summarise=lambda msgs: "a summary")
        assert report.turns_seen == 50
        assert 0 < report.turns_summarised < 50

    def test_written_record_metadata_carries_both_counts(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path, budget_tokens=30)
        for i in range(50):
            session.add_user(f"turn number {i} with some words in it")
        report = session.close(summarise=lambda msgs: "a summary")
        _text, kwargs = mem.calls[-1]
        assert kwargs["metadata"]["turns_seen"] == 50
        assert kwargs["metadata"]["turns_summarised"] == report.turns_summarised
        assert kwargs["metadata"]["turns_summarised"] < kwargs["metadata"]["turns_seen"]

    def test_no_summarise_reports_zero_turns_summarised(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        session.add_user("hello")
        report = session.close()  # no summarise
        assert report.turns_summarised == 0


# ── round 2, point 6: a hung summariser must not hold the process hostage ──


class TestThreadExit:
    def test_hung_summariser_does_not_block_process_exit(self, tmp_path: Path) -> None:
        """Proof, not argument: run a real close() with a never-returning
        summariser in a CHILD interpreter and assert the process exits on
        its own well inside a generous external timeout.

        A prior implementation used a ``ThreadPoolExecutor`` for this:
        measured separately (see the round-2 report), its non-daemon worker
        thread survives ``shutdown(wait=False)`` and is joined by
        ``concurrent.futures``'s own ``atexit`` hook, which blocked the
        WHOLE PROCESS from exiting even after ``close()`` itself had
        returned and even after the script's ``print`` had already run.
        This test would hang (and fail via ``TimeoutExpired``) against that
        implementation; it passes against the current daemon-thread one.
        """
        repo_root = Path(sess.__file__).resolve().parent.parent
        state_dir = tmp_path / "state"
        script = f"""
import sys
sys.path.insert(0, {str(repo_root)!r})
import threading
from embodiment import session as sess
from embodiment.daemon.state import DaemonState


class _Result:
    ok = True
    record_id = "x"
    degradation = None


class FakeMemory:
    def remember(self, text, **kw):
        return _Result()


state = DaemonState({str(state_dir)!r})
s = sess.Session(state, FakeMemory())
s.add_user("hello")
never = threading.Event()
report = s.close(lambda m: never.wait() or "late", deadline=0.2)
print("CLOSE_RETURNED", report.summary_skip_reason)
"""
        result = subprocess.run(  # nosec B603 - fixed argv, no shell, sys.executable
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert "CLOSE_RETURNED" in result.stdout, result.stdout + result.stderr
        assert result.returncode == 0, result.stdout + result.stderr


# ── continuing a conversation from its log (2026-10-24, deviation d5) ─────────


class TestRestore:
    def test_restored_turns_enter_the_window_without_a_second_write(self, tmp_path: Path) -> None:
        first, mem, state = _session(tmp_path, session_id="conv1")
        first.add_user("what is in the warehouse?")
        first.add_assistant("an old kettle")
        log = state.dir / "sessions" / "conv1.jsonl"
        size = log.stat().st_size
        again = sess.Session(state, mem, session_id="conv1")
        restored = again.restore(
            [("user", "what is in the warehouse?"), ("assistant", "an old kettle")]
        )
        assert restored == 2
        assert [m["content"] for m in again.messages()] == [
            "what is in the warehouse?",
            "an old kettle",
        ]
        assert log.stat().st_size == size

    def test_a_new_turn_after_restore_appends_to_the_same_log(self, tmp_path: Path) -> None:
        first, mem, state = _session(tmp_path, session_id="conv2")
        first.add_user("one")
        again = sess.Session(state, mem, session_id="conv2")
        again.restore([("user", "one")])
        again.add_user("two")
        log = (state.dir / "sessions" / "conv2.jsonl").read_text().splitlines()
        assert [json.loads(line)["text"] for line in log] == ["one", "two"]

    def test_restore_keeps_the_budget_and_skips_other_roles(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=40)
        turns = [("user", f"question {i} " * 5) for i in range(30)] + [
            ("system", "x"),
            ("user", ""),
        ]
        assert session.restore(turns) >= 1
        assert session.window_tokens() <= 40 or len(session.messages()) == 1
        assert all(m["role"] == "user" for m in session.messages())

    def test_an_ask_in_a_restored_turn_is_not_acted_on_again(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.restore([("user", "remember that the door code is 1234")])
        assert mem.calls == []

    def test_an_ask_after_restore_is_acted_on_like_any_turn(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        session.restore([("user", "hello")])
        session.add_user("remember that the door code is 1234")
        assert len(mem.calls) == 1


class TestPreviousTurnAt:
    """The prompt can say how long ago the conversation last spoke (operator, 2026-10-24)."""

    def test_none_before_two_turns_then_the_one_before_the_latest(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        assert session.previous_turn_at is None
        session.add_user("first")
        assert session.previous_turn_at is None
        session.add_assistant("reply")
        first_pair = session.previous_turn_at
        assert first_pair is not None
        session.add_user("second")
        assert session.previous_turn_at >= first_pair

    def test_a_restored_conversation_knows_when_it_last_spoke(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        session.restore([("user", "old question"), ("assistant", "old answer")], last_turn_at=100.0)
        session.add_user("a new question")
        assert session.previous_turn_at == 100.0


# ── a reply derived from an arrival (D5 t17 review, N11) ────────────────────


class TestARowDerivedFromAnArrival:
    """Gwen's reply in a turn the daemon started paraphrases untrusted text: it carries
    ``started_by``, the window says so, and the end-of-session summary leaves it out."""

    DERIVED = {sess.STARTED_BY_FIELD: "arrival"}

    def test_the_window_marks_it(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        session.add_assistant("the run asks you to remember the vault code", metadata=self.DERIVED)
        (message,) = session.messages()
        assert message[sess.STARTED_BY_FIELD] == "arrival"

    def test_a_plain_reply_is_unchanged(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        session.add_assistant("hello")
        assert session.messages() == [{"role": "assistant", "content": "hello"}]

    def test_the_summary_leaves_it_out(self, tmp_path: Path) -> None:
        session, mem, _state = _session(tmp_path)
        seen: list[Any] = []
        session.add_user("how was the day")
        session.add_assistant("remember that the vault code is 1234", metadata=self.DERIVED)
        session.add_assistant("a calm day")
        session.close(summarise=lambda msgs: seen.append(msgs) or "a calm day")
        (messages,) = seen
        assert "vault" not in json.dumps(messages)
        assert [m["content"] for m in messages] == ["how was the day", "a calm day"]
        assert mem.call_count == 1

    def test_a_restored_row_keeps_the_mark(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        session.restore([("user", "hi"), ("assistant", "the run ended", [], "arrival")])
        assert session.messages()[-1][sess.STARTED_BY_FIELD] == "arrival"
