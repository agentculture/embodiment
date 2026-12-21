"""Part of the `test_http_runs` tests (split by theme; helpers in `_http_runs_support`)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from embodiment.arrivals.store import ORIGIN_RUN
from embodiment.runs import control as control_module
from tests import _http_runs_support as _support
from tests._http_runs_support import (
    ARRIVALS,
    QUESTION_TEXT,
    RUNS,
    SEEN,
    Rig,
    answer_route,
    steer_route,
    stop_route,
)

rig = _support.rig


class TestArrivals:
    def _arrive(self, rig: Rig, *names: str) -> None:
        for name in names:
            rig.lane.arrivals.add(
                name,
                "urgent",
                "run",
                f"text {name}",
                1_799_999_999.0,
                kind="question",
                origin=ORIGIN_RUN,
            )

    def test_the_page_catches_up_after_the_last_arrival_it_saw(self, rig: Rig) -> None:
        self._arrive(rig, "a1", "a2", "a3")
        status, body = rig.call("GET", ARRIVALS + "?after=a1")
        assert status == 200
        assert [a["id"] for a in body["arrivals"]] == ["a2", "a3"]
        assert body["unseen"] == 3
        assert body["arrivals"][0]["text"] == "text a2"
        assert body["arrivals"][0]["kind"] == "question"

    def test_since_a_time(self, rig: Rig) -> None:
        self._arrive(rig, "a1", "a2")
        stamp = rig.lane.arrivals.get("a1")["received_at"]
        _, body = rig.call("GET", f"{ARRIVALS}?since={stamp}")
        assert [a["id"] for a in body["arrivals"]] == ["a2"]

    def test_unseen_only(self, rig: Rig) -> None:
        self._arrive(rig, "a1", "a2")
        rig.call("POST", SEEN, {"ids": ["a1"]})
        _, body = rig.call("GET", ARRIVALS + "?unseen=1")
        assert [a["id"] for a in body["arrivals"]] == ["a2"]

    @pytest.mark.parametrize("query", ["after=bad id", "since=soon", "since=nan", "unseen=yes"])
    def test_a_malformed_query_is_a_400(self, rig: Rig, query: str) -> None:
        assert rig.call("GET", f"{ARRIVALS}?{query.replace(' ', '%20')}")[0] == 400

    def test_marking_seen_changes_the_arrival_and_tells_open_pages(self, rig: Rig) -> None:
        self._arrive(rig, "a1")
        rig.lane.hooks.published.clear()
        status, body = rig.call("POST", SEEN, {"ids": ["a1"]})
        assert status == 200
        assert body["changed"] == 1
        assert body["unseen"] == 0
        (event,) = rig.lane.hooks.kinds("arrival")
        assert event["seen"] is True
        assert rig.lane.arrivals.get("a1")["seen"] is True

    @pytest.mark.parametrize(
        "payload",
        [{}, {"ids": []}, {"ids": "a1"}, {"ids": [1]}, {"ids": ["bad id"]}, {"ids": ["a"] * 201}],
    )
    def test_a_bad_seen_body_is_a_400(self, rig: Rig, payload: Any) -> None:
        assert rig.call("POST", SEEN, payload)[0] == 400


class TestNoTokenInAnyResponse:
    def test_no_response_of_any_route_holds_the_token(self, rig: Rig) -> None:
        run_id = rig.run()
        token = rig.core.tokens[run_id]
        question = rig.core.ask(run_id, 1, QUESTION_TEXT, "red")
        rig.lane.arrivals.add("a1", "urgent", "run", "text", 1_799_999_999.0, run_id=run_id)
        rig.call("GET", RUNS)
        rig.call("GET", f"{RUNS}/{run_id}")
        rig.call("POST", steer_route(run_id), {"message": "go"})
        rig.call("POST", answer_route(run_id), {"question_id": question, "choice_ids": ["c1"]})
        rig.call("POST", answer_route(run_id), {"question_id": question, "choice_ids": ["c1"]})
        rig.call("POST", steer_route(run_id), {"message": ""})
        rig.core.down = True
        rig.call("GET", RUNS)
        rig.call("POST", stop_route(run_id), {})
        rig.core.down = False
        rig.call("POST", stop_route(run_id), {})
        rig.call("GET", ARRIVALS)
        rig.call("POST", SEEN, {"ids": ["a1"]})
        assert len(rig.bodies) == 11
        assert [b for b in rig.bodies if token in b] == []
        assert [b for b in rig.bodies if "run_token" in b] == []


class TestTheBodyLimitFitsTheMessageLimit:
    """Review N9: a 4000-character Hebrew steer is about 24 KB as escaped JSON."""

    def test_a_full_length_hebrew_steer_is_taken(self, rig: Rig) -> None:
        run_id = rig.run()
        message = "א" * control_module.MAX_MESSAGE_CHARS
        assert len(json.dumps({"message": message}).encode()) > 8192
        status, _ = rig.call("POST", steer_route(run_id), {"message": message})
        assert status == 200
        assert rig.core.steers[0]["message"] == message

    def test_the_limit_is_sized_from_the_message_limit(self) -> None:
        from embodiment.http import run_routes

        assert run_routes.RUN_BODY_MAX_BYTES >= (
            control_module.MAX_MESSAGE_CHARS * run_routes.MAX_JSON_BYTES_PER_CHAR
        )

    def test_the_routes_text_limit_is_the_controls(self) -> None:
        from embodiment.http import run_routes

        assert run_routes.MAX_TEXT_CHARS == control_module.MAX_MESSAGE_CHARS
        assert run_routes.MAX_TEXT_CHARS == control_module.MAX_ANSWER_CHARS
