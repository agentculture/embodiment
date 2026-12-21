"""embodiment.session — one session's conversational state.

Three acceptance criteria, three classes of test, matching the brief:

1. ``TestWindowBudget`` — the rolling turn window never exceeds its token
   budget, drops the OLDEST turns first, and never truncates or rewrites a
   kept turn's text (the verbatim invariant applied to the window).
2. ``TestNoAudioOnDisk`` — no code path writes audio bytes to disk; a fake
   session is driven through a real :class:`~embodiment.daemon.state.DaemonState`
   and every file under the state dir is scanned afterwards.
3. ``TestRememberDiscipline`` — an explicit spoken ask writes exactly one
   record; ending a session writes exactly one attributed summary; nothing
   else ever calls ``remember``. Proved with a counting fake memory across a
   session with many turns and no ask, and again with an ask present.

A fourth group, ``TestAttack``, is the "attack your own module" pass the
task-agent preamble requires: adversarial session ids, degenerate
ask-detector input, a summariser that raises/blanks/hangs, and a privacy
sweep for planted marker text across every record and the close report.

Round 2 (this file's newer classes) is an independent operator probe run
against the REAL ``RoomMemory`` and hostile input, which found five defects
in the round-1 implementation:

1. ``TestDefaultAskDetector`` (rewritten, table-driven) — the ask detector
   fired on plain speech ABOUT remembering, not just imperatives.
2. ``TestMemoryRaises`` — a raising ``memory.remember`` propagated out of
   ``add_user``/``close``, and a second ``close()`` after that then raised
   ``AssertionError``.
3. ``TestBoundedDegradations`` — the degradation list grew without bound
   (20,000 near-identical entries from 20,000 oversized turns).
4. ``TestSummaryHonesty`` — the summary record's own metadata implied it
   covered the whole session when it only ever saw the current window.
5. ``TestThreadExit`` — a hung summariser's worker thread (a
   ``ThreadPoolExecutor``, non-daemon) measurably kept the whole PROCESS
   alive past its own ``main()`` returning, proven with a subprocess.

Round 3 is an independent 27B-model review of round 2's commit, reproduced by
the operator, which found three more defects:

1. ``TestWindowPerformance`` — ``_enforce_budget`` recounted the WHOLE window
   on every pop (O(window size) per turn), and zero-cost turns
   (``add_user("")``) accumulated without bound since they never trigger
   eviction: 20,000 empty turns then one 15 kB turn measured 24.4 seconds
   inside a single ``add_assistant`` call.
2. ``TestDefaultAskDetector`` (extended again) — the trigger was checked in
   EVERY clause, so a non-imperative first clause ("don't you see, ...") or
   a "?" anywhere but the end ("...? sorry, wrong chat") still matched.
3. ``TestAttack.test_untrusted_memory_code_and_record_id_are_sanitized`` —
   a fake ``memory`` whose ``degradation.code`` and ``record_id`` carried a
   marker string landed that marker in ``session.degradations`` and
   ``report.to_dict()``; both are now allow-listed/shape-checked.

Also pinned (not a defect, a reviewer claim rejected with evidence — see
``TestAttack.test_lone_surrogate_does_not_raise``): a lone UTF-16 surrogate in
turn text does NOT raise through ``TranscriptLog.write``, because
``json.dumps``'s default ``ensure_ascii=True`` escapes it as ``\\ud800``
rather than trying to encode it as UTF-8.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment import session as sess
from embodiment.context import count_tokens_chars
from tests._session_support import FakeMemory, _session, _state

# ── criterion 1: the window ─────────────────────────────────────────────────


class TestWindowBudget:
    def test_window_never_exceeds_budget_after_many_turns(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=200)
        for i in range(200):
            session.add_user(f"user message number {i} " * 3)
            session.add_assistant(f"assistant reply number {i} " * 3)
        assert session.window_tokens() <= 200 or len(session.messages()) == 1

    def test_drops_oldest_first(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=60)
        session.add_user("AAAA")
        session.add_assistant("BBBB")
        session.add_user("CCCC" * 300)  # far over budget alone -> forces a drop
        msgs = session.messages()
        texts = [m["content"] for m in msgs]
        # The newest turn must survive; something from the front must be gone.
        assert texts[-1] == "CCCC" * 300
        assert "AAAA" not in texts

    def test_kept_turn_text_is_verbatim_never_truncated(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=5000)
        text = "hello " * 10 + "world"
        session.add_user(text)
        msgs = session.messages()
        assert msgs[-1]["content"] == text

    def test_single_oversized_turn_is_kept_not_crashed(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=10)
        huge = "x" * 5000
        session.add_user(huge)  # must not raise
        msgs = session.messages()
        assert msgs[-1]["content"] == huge
        codes = [d.code for d in session.degradations]
        assert sess.CODE_TURN_EXCEEDS_BUDGET in codes

    def test_empty_window_reports_zero_tokens(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        assert session.messages() == []
        assert session.window_tokens() == 0

    def test_injectable_counter_is_used(self, tmp_path: Path) -> None:
        calls: list[list[dict[str, Any]]] = []

        def counter(messages: list[dict[str, Any]]) -> int:
            calls.append(messages)
            return 0  # never over budget

        session, _mem, _state = _session(tmp_path, budget_tokens=1, count_tokens=counter)
        session.add_user("hi")
        assert calls  # our counter was actually consulted

    def test_zero_cost_turn_is_not_added_to_the_window(self, tmp_path: Path) -> None:
        # round 3: a turn whose own estimate is 0 is transcripted and counted
        # in turns_seen, but never enters the window at all - there is
        # nothing for the budget check to ever evict it for.
        session, _mem, _state = _session(tmp_path, budget_tokens=100)
        session.add_user("")
        assert session.messages() == []
        assert session.window_tokens() == 0
        assert session.turns_seen == 1


# ── round 3, point 1: O(1) amortised enforcement, zero-cost turns bounded ──


class TestWindowPerformance:
    def test_count_tokens_call_count_is_linear_in_turns_not_quadratic(self, tmp_path: Path) -> None:
        """The operator's "better" ask: count calls rather than wall-clock.

        One call per turn (to estimate THAT turn's own cost) - never a
        recount of the whole window on every eviction, which is what made
        the old ``_enforce_budget`` O(window size) per pop.
        """
        calls = 0

        def counting_counter(messages: list[dict[str, Any]]) -> int:
            nonlocal calls
            calls += 1
            return count_tokens_chars(messages)

        session, _mem, _state = _session(tmp_path, budget_tokens=50, count_tokens=counting_counter)
        self._isolate_from_transcript_io(session)
        n = 500
        for i in range(n):
            session.add_user(f"turn number {i} with a handful of words in it")
        assert calls == n, f"expected exactly {n} counter calls (one per turn), got {calls}"

    @staticmethod
    def _isolate_from_transcript_io(session: "sess.Session") -> None:
        """Stub the transcript write to a no-op, AFTER construction.

        t4's ``TranscriptLog.write`` does a full bounded-log rewrite +
        ``fsync`` per line — independently measured here at ~3.6ms/call
        REGARDLESS of ``max_bytes``, i.e. dominated by the fsync itself, not
        by window enforcement. The operator flagged that cost as a SEPARATE,
        already-tracked issue ("Not yours... already being fixed on another
        branch. Do not work around it.") — this stub does not touch
        session.py or the transcript layer at all, so it isolates the thing
        THIS round's point 1 is actually about (window enforcement) from
        that unrelated, disk-bound cost for the purpose of measurement only.
        """
        session.transcript.write = lambda *args, **kwargs: None  # type: ignore[method-assign]

    def test_20k_empty_turns_then_one_large_turn_is_fast(self, tmp_path: Path) -> None:
        """Reproduces the operator-measured scenario at the same scale.

        Old behaviour: 24.4s for this exact shape (20,000 empties then one
        15 kB turn), because each empty turn never evicts and each later
        append rescans the whole window. Measured against the fix (isolated
        from the unrelated transcript-write cost, see
        ``_isolate_from_transcript_io``): ~8ms. The bound below is a huge,
        CI-safe multiple of that — it would still fail hard against the old
        O(n^2) behaviour while never flaking on a loaded box.
        """
        session, _mem, _state = _session(tmp_path, budget_tokens=1000)
        self._isolate_from_transcript_io(session)
        start = time.perf_counter()
        for _ in range(20_000):
            session.add_user("")
        session.add_assistant("x" * 15_000)
        elapsed = time.perf_counter() - start
        assert elapsed < 2.0, f"took {elapsed:.3f}s; expected well under a second"
        assert session.turns_seen == 20_001

    def test_4k_one_char_turns_then_large_turn_is_fast(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path, budget_tokens=1000)
        self._isolate_from_transcript_io(session)
        start = time.perf_counter()
        for _ in range(4_000):
            session.add_user("x")
        session.add_assistant("x" * 16_000)
        elapsed = time.perf_counter() - start
        assert elapsed < 2.0, f"took {elapsed:.3f}s; expected well under a second"


# ── criterion 2: no audio, ever ─────────────────────────────────────────────


class TestNoAudioOnDisk:
    def test_add_user_and_add_assistant_have_no_bytes_parameter(self) -> None:
        import inspect

        for name in ("add_user", "add_assistant"):
            sig = inspect.signature(getattr(sess.Session, name))
            for param in sig.parameters.values():
                assert (
                    param.annotation in (inspect._empty, str, Optional[str])
                    or "bytes" not in str(param.annotation).lower()
                )

    def test_bytes_input_is_rejected_not_silently_written(self, tmp_path: Path) -> None:
        session, _mem, _state = _session(tmp_path)
        with pytest.raises(TypeError):
            session.add_user(b"\x00\x01\x02")  # type: ignore[arg-type]

    def test_state_dir_holds_only_expected_files_after_a_fake_session(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        mem = FakeMemory()
        session = sess.Session(state, mem, added_by="gwen-test")
        session.add_user("hello there, this is a spoken line")
        session.add_assistant("hi! how can I help?")
        session.add_user("תזכרי שאני אוהב קפה שחור")
        session.close(summarise=lambda msgs: "a short summary of the chat")

        all_files = sorted(p for p in state.dir.rglob("*") if p.is_file())
        allowed_names = {"embodiment.log", "degradations.jsonl"}
        for path in all_files:
            if path.parent.name == "sessions":
                assert path.suffix == ".jsonl"
                continue
            assert path.name in allowed_names, f"unexpected file: {path}"

        transcript_path = state.dir / "sessions" / f"{session.session_id}.jsonl"
        assert transcript_path.exists()
        raw = transcript_path.read_bytes()
        # every line must decode as UTF-8 JSON with only the expected keys
        for line in raw.splitlines():
            if not line.strip():
                continue
            record = json.loads(line.decode("utf-8"))
            assert set(record.keys()) <= {"ts", "role", "text"}
            assert isinstance(record["text"], str)
