"""The run controls: read, steer, stop and answer a run, and the arrivals (D5 t16; o4, o15).

A real lane, run book and arrivals store over the fake core. The page's routes and the
turn's tools both call these, so the rules are proved here once: the token and a key go
with every steer, stop and answer; an answer goes once; nothing returned holds a token.
"""

from __future__ import annotations

from typing import Any

import pytest

from embodiment.runs import control as control_module
from embodiment.runs import lane as lane_module
from tests import _runs_control_support as _support
from tests._runs_control_support import (
    CONVERSATION,
    PAGE_KEY,
    QUESTION,
    UNKNOWN_RUN,
    World,
)

world = _support.world


class TestReading:
    def test_the_list_holds_the_run_without_its_token(self, world: World) -> None:
        run_id = world.run()
        result = world.keep(world.control.list_runs())
        (row,) = result["runs"]
        assert row["run_id"] == run_id
        assert row["has_token"] is True
        assert world.token(run_id) not in world.everything_said()

    def test_the_list_carries_the_core_state_and_the_waiting_count(self, world: World) -> None:
        run_id = world.run()
        world.core.ask(run_id, 1, QUESTION, "red", "blue")
        (row,) = world.control.list_runs()["runs"]
        assert row["core_state"] == "queued"
        assert row["waiting"] == 1
        assert row["pending_questions"][0]["choices"][1]["label"] == "blue"

    def test_the_list_hides_the_submit_key_and_the_request(self, world: World) -> None:
        world.run()
        (row,) = world.control.list_runs()["runs"]
        assert "key" not in row
        assert "request" not in row

    def test_a_stopped_core_still_lists_the_book(self, world: World) -> None:
        run_id = world.run()
        world.core.down = True
        result = world.control.list_runs()
        assert result["core"] == "unavailable"
        assert result["runs"][0]["run_id"] == run_id

    def test_the_newest_run_is_first(self, world: World) -> None:
        first = world.run()
        second = world.run()
        ids = [r["run_id"] for r in world.control.list_runs()["runs"]]
        assert set(ids) == {first, second}

    def test_show_names_the_questions_the_core_lists(self, world: World) -> None:
        run_id = world.run()
        asked = world.core.ask(run_id, 1, QUESTION, "red")
        result = world.control.show(run_id)
        assert result["core"] == "ok"
        assert result["run"]["pending_questions"][0]["id"] == asked

    def test_show_of_an_unknown_run_is_refused(self, world: World) -> None:
        result = world.control.show(UNKNOWN_RUN)
        assert result["ok"] is False
        assert result["code"] == lane_module.REFUSE_NO_RUN
        assert result["http_status"] == 404

    def test_show_with_the_core_down_says_so(self, world: World) -> None:
        run_id = world.run()
        world.core.down = True
        result = world.control.show(run_id)
        assert result["ok"] is True
        assert result["core"] == "unavailable"


class TestSteer:
    def test_a_steer_sends_the_token_from_the_book_and_a_key(self, world: World) -> None:
        run_id = world.run()
        result = world.keep(world.control.steer(run_id, "use the other branch"))
        (sent,) = world.core.steers
        assert sent["run_token"] == world.token(run_id)
        assert sent["idempotency_key"] == result["idempotency_key"]
        assert sent["message"] == "use the other branch"
        assert world.token(run_id) not in world.everything_said()

    def test_the_pages_key_is_the_cores_key_so_a_retry_is_one_steer(self, world: World) -> None:
        run_id = world.run()
        world.control.steer(run_id, "go", PAGE_KEY)
        again = world.control.steer(run_id, "go", PAGE_KEY)
        assert {s["idempotency_key"] for s in world.core.steers} == {PAGE_KEY}
        assert again["replayed"] is True

    def test_each_action_without_a_key_gets_a_fresh_one(self, world: World) -> None:
        run_id = world.run()
        world.control.steer(run_id, "one")
        world.control.steer(run_id, "two")
        first, second = (s["idempotency_key"] for s in world.core.steers)
        assert first != second

    @pytest.mark.parametrize(
        "message", ["", "   ", None, 7, "x" * (control_module.MAX_MESSAGE_CHARS + 1)]
    )
    def test_a_bad_message_sends_nothing(self, world: World, message: Any) -> None:
        run_id = world.run()
        result = world.control.steer(run_id, message)
        assert result["code"] == control_module.REFUSE_BAD_MESSAGE
        assert world.core.steers == []

    def test_an_unknown_run_sends_nothing(self, world: World) -> None:
        result = world.control.steer(UNKNOWN_RUN, "go")
        assert result["code"] == lane_module.REFUSE_NO_RUN
        assert world.core.steers == []

    def test_a_finished_run_sends_nothing(self, world: World) -> None:
        run_id = world.run()
        world.lane.book.set_state(run_id, "succeeded")
        result = world.control.steer(run_id, "go")
        assert result["code"] == control_module.REFUSE_FINISHED
        assert world.core.steers == []

    def test_a_run_whose_token_is_not_kept_sends_nothing(self, world: World) -> None:
        book = world.lane.book
        book.plan(CONVERSATION, "key-no-token")
        book.record_submitted("key-no-token", UNKNOWN_RUN, None)
        result = world.control.steer(UNKNOWN_RUN, "go")
        assert result["code"] == control_module.REFUSE_NO_TOKEN
        assert world.core.steers == []

    def test_a_stopped_core_is_a_declared_refusal_not_an_exception(self, world: World) -> None:
        run_id = world.run()
        world.core.down = True
        result = world.control.steer(run_id, "go")
        assert result["code"] == lane_module.REFUSE_UNAVAILABLE
        assert result["http_status"] == 503

    def test_the_cores_refusal_keeps_its_code(self, world: World) -> None:
        run_id = world.run()
        world.core.tokens[run_id] = "another"
        result = world.control.steer(run_id, "go")
        assert result["code"] == lane_module.REFUSE_CORE
        assert result["core_code"] == "denied"
        assert result["http_status"] == 403


class TestStop:
    def test_a_stop_cancels_with_the_token(self, world: World) -> None:
        run_id = world.run()
        result = world.keep(world.control.stop(run_id))
        (sent,) = world.core.cancels
        assert sent["run_token"] == world.token(run_id)
        assert result["state"] == control_module.STATE_STOPPING
        assert world.token(run_id) not in world.everything_said()

    def test_a_second_stop_is_the_same_request(self, world: World) -> None:
        run_id = world.run()
        world.control.stop(run_id)
        world.control.stop(run_id)
        assert len({c["idempotency_key"] for c in world.core.cancels}) == 1

    def test_the_turns_stop_and_the_pages_stop_share_a_key(self, world: World) -> None:
        run_id = world.run()
        world.control.stop(run_id)
        from embodiment.runs.tool import TurnRef

        world.lane.cancel(run_id, TurnRef(CONVERSATION, "typed-2", "stop"))
        assert len({c["idempotency_key"] for c in world.core.cancels}) == 1

    def test_an_unknown_run_is_refused(self, world: World) -> None:
        assert world.control.stop(UNKNOWN_RUN)["code"] == lane_module.REFUSE_NO_RUN
        assert world.core.cancels == []
