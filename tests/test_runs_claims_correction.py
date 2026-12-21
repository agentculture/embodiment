"""Reply claims: the correction and the off-path worker (split from ``test_runs_claims.py``)."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any

import pytest

from embodiment import decider as decider_module
from embodiment.decider import DeciderAnswer
from embodiment.runs import replies as replies_module
from tests._runs_claims_support import (
    CLAIM,
    CLEAR,
    CONVERSATION,
    C,
    Decider,
    Host,
    Lane,
    _check,
    _drain,
    _reply,
)

# ── a claim, and what fails safe ─────────────────────────────────────────────────────


class TestTheCorrection:
    def test_a_claim_writes_one_row_publishes_one_event_and_records_it(self) -> None:
        host = Host()
        check = _check(host=host)
        check.after_reply(Lane(), _reply())
        _drain(check)
        correction = replies_module.claim_correction("en")
        assert host.rows == [(CONVERSATION, correction)]
        (event,) = host.events
        assert event == {
            "text": correction,
            "conversation": CONVERSATION,
            C.CORRECTION_FIELD: C.CORRECTION_RUN_CLAIM,
            "typed": True,
            C.CORRECTS_FIELD: "ref-typed-1",
        }
        assert host.named == ["ref-typed-1"]
        assert [code for code, _ in host.records] == [C.RUN_CLAIM_CORRECTED]
        assert CLAIM not in host.records[0][1]
        status = check.status()
        assert status["claims"] == 1
        assert status["corrections_written"] == 1
        assert status["asked"] == 1

    def test_a_spoken_reply_marks_the_event_as_not_typed(self) -> None:
        host = Host()
        check = _check(host=host)
        check.after_reply(Lane(), _reply(turn="voice-4", spoken=True))
        _drain(check)
        assert host.events[0]["typed"] is False

    def test_the_hebrew_correction(self) -> None:
        host = Host()
        check = _check(host=host)
        check.after_reply(Lane(), _reply("התחלתי ריצה.", language="he"))
        _drain(check)
        assert host.rows[0][1] == replies_module.CLAIM_CORRECTION["he"]
        assert "ריצה" in host.rows[0][1]

    def test_the_english_correction_says_what_and_where(self) -> None:
        text = replies_module.claim_correction("en")
        for word in ("started", "stopped", "steered", "answered", "Runs view"):
            assert word in text

    def test_any_other_language_reads_as_hebrew_like_the_honest_replies(self) -> None:
        assert replies_module.claim_correction("fr") == replies_module.CLAIM_CORRECTION["he"]

    def test_clear_writes_nothing_and_is_counted(self) -> None:
        host = Host()
        check = _check(Decider(0.2), host=host)
        check.after_reply(Lane(), _reply(CLEAR))
        _drain(check)
        assert host.rows == []
        assert host.events == []
        assert check.status()["clear"] == 1
        assert check.status()["last_latency_s"] == 0.4

    @pytest.mark.parametrize(
        ("decider", "code"),
        [
            (Decider(code=decider_module.DECIDER_TIMEOUT), decider_module.DECIDER_TIMEOUT),
            (Decider(code=decider_module.DECIDER_UNAVAILABLE), decider_module.DECIDER_UNAVAILABLE),
            (
                Decider(answer=DeciderAnswer(probabilities={"x": 1.0})),
                decider_module.DECIDER_BAD_ANSWER,
            ),
            (
                Decider(answer=DeciderAnswer(code=decider_module.DECIDER_BAD_ANSWER)),
                decider_module.DECIDER_BAD_ANSWER,
            ),
        ],
    )
    def test_undecided_writes_nothing_and_is_counted_by_code(self, decider: Any, code: str) -> None:
        host = Host()
        check = _check(decider, host=host)
        check.after_reply(Lane(), _reply())
        _drain(check)
        assert host.rows == []
        assert host.events == []
        status = check.status()
        assert status["undecided"] == 1
        assert status["undecided_codes"] == {code: 1}
        assert status["last_code"] == code
        assert [c for c, _ in host.records] == [C.RUN_CLAIM_UNDECIDED]

    def test_a_correction_that_cannot_be_written_is_still_published_and_recorded(self) -> None:
        host = Host(write_ok=False)
        check = _check(host=host)
        check.after_reply(Lane(), _reply())
        _drain(check)
        (event,) = host.events
        assert check.status()["corrections_written"] == 0
        assert C.RUN_CLAIM_NOT_WRITTEN in [c for c, _ in host.records]
        # where it would stand is unknown: it says it corrects an earlier reply
        assert event["text"] == replies_module.claim_correction("en", late=True)
        assert event[C.CORRECTS_FIELD] == "ref-typed-1"

    def test_a_late_row_is_published_in_the_wording_written(self) -> None:
        host = Host(late=True)
        check = _check(host=host)
        check.after_reply(Lane(), _reply(spoken=True, turn="voice-2"))
        _drain(check)
        late = replies_module.claim_correction("en", late=True)
        assert host.rows == [(CONVERSATION, late)]
        assert host.events[0]["text"] == late
        assert host.events[0][C.CORRECTS_FIELD] == "ref-voice-2"

    def test_a_write_answering_another_wording_is_not_written(self) -> None:
        host = Host()
        host.write = lambda _c: "something else"  # type: ignore[method-assign]
        check = _check(host=host)
        check.after_reply(Lane(), _reply())
        _drain(check)
        assert check.status()["corrections_written"] == 0
        assert C.RUN_CLAIM_NOT_WRITTEN in [c for c, _ in host.records]

    def test_the_late_wording_names_an_earlier_reply_not_the_last(self) -> None:
        english = replies_module.claim_correction("en", late=True)
        assert "earlier reply" in english
        assert "not my last one" in english
        assert "just now" not in english
        hebrew = replies_module.claim_correction("he", late=True)
        assert hebrew == replies_module.CLAIM_CORRECTION_LATE["he"]
        assert hebrew != replies_module.CLAIM_CORRECTION["he"]


# ── off the reply path ───────────────────────────────────────────────────────────────


class TestOffTheReplyPath:
    def test_a_slow_decider_does_not_delay_the_turn(self) -> None:
        gate = threading.Event()
        decider = Decider(gate=gate)
        stop = threading.Event()
        check = _check(decider)
        check.start(stop)
        try:
            started = time.monotonic()
            for n in range(3):
                check.after_reply(Lane(), _reply(turn=f"typed-{n}"))
            assert time.monotonic() - started < 0.2
        finally:
            gate.set()
            assert check.stop(stop, 3.0) is True

    def test_the_queue_is_bounded_and_drops_the_oldest(self) -> None:
        host = Host()
        check = _check(host=host, max_waiting=2)
        for n in range(1, 5):
            check.after_reply(Lane(), _reply(turn=f"typed-{n}"))
        assert check.waiting() == 2
        status = check.status()
        assert status["dropped_full"] == 2
        assert [c for c, _ in host.records].count(C.RUN_CLAIM_DROPPED) == 2
        _drain(check)
        assert [e[C.CORRECTS_FIELD] for e in host.events] == ["ref-typed-3", "ref-typed-4"]

    def test_the_worker_checks_and_stops(self) -> None:
        host = Host()
        stop = threading.Event()
        check = _check(host=host)
        check.start(stop, poll_s=0.01)
        check.after_reply(Lane(), _reply())
        deadline = time.monotonic() + 3.0
        while not host.events and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(host.events) == 1
        assert check.stop(stop, 3.0) is True
        assert check.status()["worker"] == "stopped"

    def test_stop_drops_what_waits_and_counts_it(self) -> None:
        check = _check()
        check.after_reply(Lane(), _reply())
        assert check.stop(threading.Event(), 1.0) is True
        assert check.waiting() == 0
        assert check.status()["closed"] == 1

    def test_a_fault_in_a_check_is_counted_and_never_ends_the_worker(self) -> None:
        host = Host()
        check = _check(host=host)

        def broken(data: Any) -> None:
            raise RuntimeError("bus down")

        check.bind(replace(host.host(), publish=broken))
        check.after_reply(Lane(), _reply())
        assert check.safe_pump() is False
        assert check.status()["faults"] == 1
        assert C.RUN_CLAIM_FAULT in [c for c, _ in host.records]
