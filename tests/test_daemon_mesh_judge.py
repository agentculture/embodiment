"""Daemon wiring D (t15), the mesh judge: the role judge on the daemon's seam."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from embodiment import mesh_asks
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from tests import _daemon_mesh_support as _support
from tests import test_daemon_app as base
from tests._daemon_mesh_support import (
    AGENT,
    ANSWER,
    MENTION,
    QUESTION,
    _ask_once,
    _call,
    _lane,
    _mesh_events,
    _push_thread_answer,
    _registered,
    _wired,
    wait_for,
)
from tests.test_mesh_client import FakeIrcd, make_config

harness = _support.harness
ircd = _support.ircd


# ── "was it for me?": the judge decides answer vs. chatter (review of #117, 3) ─


class Judge:
    """A scripted judge: replies in order (an exception is raised), records each call."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> Any:
        self.calls.append(messages)
        reply = self.replies.pop(0) if self.replies else '{"answers": null}'
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _push_line(ircd: FakeIrcd, text: str, sender: str = AGENT) -> None:
    ircd.push(f":{sender}!a@127.0.0.1 PRIVMSG #general :{text}")


class TestTheJudge:
    def _asked(self, harness: Any, ircd: FakeIrcd, tmp_path: Path, judge: Judge) -> Any:
        h = _wired(
            harness,
            _lane(tmp_path, make_config(ircd), judge=judge),
            _call("ask_culture", question=QUESTION),
            ModelResponse(content=base.REPLY),
        )
        h.app.start()
        h.thread = _ask_once(h, ircd)
        return h

    def test_a_plain_line_the_judge_names_lands_as_the_answer(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge('{"answers": null}', '{"answers": "Q1"}')
        h = self._asked(harness, ircd, tmp_path, judge)
        _push_line(ircd, "anyone for lunch?", sender="spark-bob")
        wait_for(lambda: h.app.status()["mesh"]["judge_not_answers"] == 1)
        _push_line(ircd, ANSWER)  # no nick, no thread: only the judge can place it
        arrived = wait_for(lambda: _mesh_events(h, "answer_arrived"))
        assert arrived[0].data["rule"] == mesh_asks.RULE_JUDGED
        assert arrived[0].data["text"] == ANSWER
        mesh = h.app.status()["mesh"]
        assert mesh["judge_calls"] == 2
        assert mesh["judge_answers"] == 1
        assert mesh["asks_answered"] == 1
        # In context: the second call saw the ask, the earlier line and the new one.
        body = judge.calls[1][1]["content"]
        assert QUESTION in body
        assert "anyone for lunch?" in body
        assert ANSWER in body

    def test_a_status_line_is_never_an_answer_and_costs_no_judge_call(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        # The judge would say yes: the filter must decide before it is asked (live run).
        judge = Judge('{"answers": "Q1"}', '{"answers": "Q1"}')
        h = self._asked(harness, ircd, tmp_path, judge)
        _push_thread_answer(ircd, h.thread, ANSWER)
        wait_for(lambda: h.app.status()["mesh"]["asks_answered"] == 1)
        status = (
            "I've responded to `spark-gwen`'s question regarding the server version. "
            "I will continue to monitor `#general` for any further inquiries."
        )
        _push_thread_answer(ircd, h.thread, status)
        _push_line(ircd, status)
        wait_for(lambda: h.app.status()["mesh"]["status_lines_skipped"] == 2)
        mesh = h.app.status()["mesh"]
        assert mesh["asks_answered"] == 1
        assert mesh["judge_calls"] == 1  # only the real answer was judged
        assert len(_mesh_events(h, "answer_arrived")) == 1

    def test_an_answer_with_a_status_sentence_beside_it_still_lands(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge('{"answers": "Q1"}')
        h = self._asked(harness, ircd, tmp_path, judge)
        mixed = "The version is 9.14.0. I'll keep monitoring the rollout."
        _push_thread_answer(ircd, h.thread, mixed)
        arrived = wait_for(lambda: _mesh_events(h, "answer_arrived"))
        assert arrived[0].data["text"] == mixed
        assert h.app.status()["mesh"]["status_lines_skipped"] == 0

    def test_a_pure_status_line_is_kept_out_of_the_judges_context(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge('{"answers": null}')
        h = self._asked(harness, ircd, tmp_path, judge)
        _push_line(ircd, "I will continue to monitor #general for any further inquiries.")
        wait_for(lambda: h.app.status()["mesh"]["status_lines_skipped"] == 1)
        _push_line(ircd, "anyone for lunch?", sender="spark-bob")
        wait_for(lambda: h.app.status()["mesh"]["judge_calls"] == 1)
        body = judge.calls[0][1]["content"]
        assert "continue to monitor" not in body
        assert "anyone for lunch?" in body

    def test_the_judge_sees_the_earlier_answer(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge('{"answers": "Q1"}', '{"answers": null}')
        h = self._asked(harness, ircd, tmp_path, judge)
        _push_thread_answer(ircd, h.thread, ANSWER)
        wait_for(lambda: h.app.status()["mesh"]["asks_answered"] == 1)
        _push_line(ircd, "thanks all", sender="spark-bob")
        wait_for(lambda: h.app.status()["mesh"]["judge_calls"] == 2)
        body = judge.calls[1][1]["content"]
        assert f'already answered by {AGENT}: "{ANSWER}"' in body

    def test_a_thread_line_the_judge_rejects_is_not_an_answer(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge('{"answers": null}')
        h = self._asked(harness, ircd, tmp_path, judge)
        _push_thread_answer(ircd, h.thread, "@spark-carol did you see this?")
        wait_for(lambda: h.app.status()["mesh"]["judge_not_answers"] == 1)
        assert _mesh_events(h, "answer_arrived") == []
        assert h.app.status()["mesh"]["asks_answered"] == 0

    def test_a_failed_judge_falls_back_to_the_rules_and_is_recorded(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge(TimeoutError("slow"))
        h = self._asked(harness, ircd, tmp_path, judge)
        _push_thread_answer(ircd, h.thread)
        arrived = wait_for(lambda: _mesh_events(h, "answer_arrived"))
        assert arrived[0].data["rule"] == mesh_asks.RULE_THREAD
        assert h.app.status()["mesh"]["judge_failed"] == 1
        assert app_module.APP_MESH_JUDGE_FAILED in h.ledger_codes()
        # The recorded detail carries the safe note: the fault class, not the
        # exception's message (safe_reason.py docstring).
        failed = [
            record
            for record in h.state.ledger.read_all()
            if record.code == app_module.APP_MESH_JUDGE_FAILED
        ]
        assert failed
        assert "complete-failed: the rules decided [TimeoutError" in failed[-1].detail
        assert "slow" not in failed[-1].detail

    def test_no_listening_ask_means_no_judge_call(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        judge = Judge()
        h = _wired(harness, _lane(tmp_path, make_config(ircd), judge=judge))
        h.app.start()
        _registered(h)
        _push_line(ircd, "chatter")
        _push_line(ircd, MENTION)
        wait_for(lambda: h.app.status()["mesh"]["agent_turns"] == 1)
        assert judge.calls == []


def test_the_role_judge_runs_on_the_daemons_seam_as_that_role(harness: Any) -> None:
    config = app_module.AppConfig(poll_interval_s=0.01)
    holder = app_module.RoleHolder(config.role, config.completion_deadline)
    seen: list[tuple[str, float]] = []

    def seam(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        seen.append(holder.current())
        return ModelResponse(content='{"answers": null}')

    h = harness(config=config, complete=seam, lanes=app_module.AppLanes(role_holder=holder))
    reply = h.app._judge_complete("senses", [{"role": "user", "content": "x"}])
    assert reply.content == '{"answers": null}'
    assert seen == [("senses", app_module.mesh_judge.JUDGE_DEADLINE_S)]
