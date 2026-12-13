"""The run routes and the arrivals read over HTTP (D5 t16; c17, h8, o4, o15).

A real server with the guard in front, and the controls of a real lane over the fake core.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest

from embodiment.arrivals.store import ORIGIN_RUN
from embodiment.http import guard as g
from embodiment.http import run_routes as rr
from embodiment.http import server as s
from embodiment.runs import control as control_module
from embodiment.runs.control import RunControl
from tests.runs_fakes import FakeCore, build_lane, start
from tests.test_http_server import Harness, build

JSON = {"Content-Type": "application/json"}
RUNS = "/api/runs"
ARRIVALS = "/api/arrivals"
SEEN = ARRIVALS + "/seen"
RUN_ONE = RUNS + "/thor-gwen.run.0001"


def steer_route(run_id: str) -> str:
    return f"{RUNS}/{run_id}/steer"


def stop_route(run_id: str) -> str:
    return f"{RUNS}/{run_id}/stop"


def answer_route(run_id: str) -> str:
    return f"{RUNS}/{run_id}/answer"


QUESTION_TEXT = "Which colour?"
ROUTES_BY_METHOD = [
    ("GET", RUNS, None),
    ("GET", RUN_ONE, None),
    ("GET", RUN_ONE + "/events", None),
    ("POST", RUN_ONE + "/steer", {"message": "go"}),
    ("POST", RUN_ONE + "/stop", {}),
    ("POST", RUN_ONE + "/answer", {"question_id": "q", "answer": "x"}),
    ("GET", ARRIVALS, None),
    ("POST", SEEN, {"ids": ["a"]}),
]


class Rig:
    """The server, the lane behind it, and the answers it gave (for the token scan)."""

    def __init__(self, tmp_path: Path, built_with: Optional[s.Controls] = None) -> None:
        self.core = FakeCore()
        self.lane = build_lane(tmp_path, self.core)
        self.control = RunControl(self.lane, self.lane.arrivals)
        controls = built_with or s.Controls(**control_module.runs_controls(self.control))
        self.built: Harness = build(controls=controls)
        self.bodies: list[str] = []

    def call(
        self, method: str, path: str, payload: Any = None, *, auth: bool = True
    ) -> tuple[int, Any]:
        body = None if payload is None else json.dumps(payload).encode()
        hdrs = self.built.headers() if auth else {}
        if body is not None:
            hdrs = {**hdrs, **JSON}
        status, raw = self.built.request(method, path, body=body, hdrs=hdrs)
        text = raw.decode()
        self.bodies.append(text)
        return status, json.loads(text) if text else None

    def run(self, conversation: str = "conv-1") -> str:
        return start(self.lane, conversation)


@pytest.fixture()
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = Rig(tmp_path)
    try:
        yield made
    finally:
        made.built.server.shutdown(2.0)


class TestTheGuard:
    @pytest.mark.parametrize(("method", "path", "payload"), ROUTES_BY_METHOD)
    def test_a_request_without_the_install_secret_is_a_401(
        self, rig: Rig, method: str, path: str, payload: Any
    ) -> None:
        status, _ = rig.call(method, path, payload, auth=False)
        assert status == 401

    @pytest.mark.parametrize(("method", "path", "payload"), ROUTES_BY_METHOD)
    def test_nothing_reaches_a_control_without_the_secret(
        self, tmp_path: Path, method: str, path: str, payload: Any
    ) -> None:
        reached: list[str] = []

        def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
            reached.append("called")
            return {"ok": True}

        controls = s.Controls(
            runs_list=spy, run_show=spy, run_events=spy, run_steer=spy, run_stop=spy,
            run_answer=spy, arrivals_after=spy, arrivals_seen=spy,
        )  # fmt: skip
        made = Rig(tmp_path, controls)
        try:
            assert made.call(method, path, payload, auth=False)[0] == 401
            assert reached == []
        finally:
            made.built.server.shutdown(2.0)

    @pytest.mark.parametrize(("method", "path", "_payload"), ROUTES_BY_METHOD)
    def test_the_inlet_credential_opens_none_of_them(
        self, method: str, path: str, _payload: Any
    ) -> None:
        inlet = "-".join(("inlet", "y" * 6, "k3y"))
        install = "-".join(("install", "x" * 6, "k3y"))
        guard = g.Guard(g.GuardConfig(install_secret=install, inlet_credential=inlet))
        headers = {"Host": "127.0.0.1:8823", "Authorization": f"Bearer {inlet}"}
        assert not guard.check(method, path, headers).allowed


class TestUnbound:
    @pytest.mark.parametrize(("method", "path", "payload"), ROUTES_BY_METHOD)
    def test_without_the_lane_every_route_says_runs_are_not_configured(
        self, tmp_path: Path, method: str, path: str, payload: Any
    ) -> None:
        made = Rig(tmp_path, s.Controls())
        try:
            status, body = made.call(method, path, payload)
            assert status == 503
            assert body["code"] == rr.RUNS_NOT_CONFIGURED_CODE
        finally:
            made.built.server.shutdown(2.0)


class TestReadingRuns:
    def test_the_list_answers_the_runs(self, rig: Rig) -> None:
        run_id = rig.run()
        status, body = rig.call("GET", RUNS)
        assert status == 200
        assert body["ok"] is True
        assert body["runs"][0]["run_id"] == run_id

    def test_show_answers_the_run_and_its_questions(self, rig: Rig) -> None:
        run_id = rig.run()
        question = rig.core.ask(run_id, 1, QUESTION_TEXT, "red")
        status, body = rig.call("GET", f"{RUNS}/{run_id}")
        assert status == 200
        asked = body["run"]["pending_questions"][0]
        assert asked["id"] == question
        assert asked["kind"] == "question"
        assert asked["text"] == QUESTION_TEXT
        assert asked["choices"] == [{"id": "c1", "label": "red"}]
        assert asked["free_text"] is False
        assert asked["multiple"] is False
        assert "answer_by" in asked

    def test_an_unknown_run_is_a_404_with_its_code(self, rig: Rig) -> None:
        status, body = rig.call("GET", "/api/runs/thor-gwen.run.9999")
        assert status == 404
        assert body["code"] == "run-refused-no-run"
        assert body["error"]["code"] == "run-refused-no-run"

    @pytest.mark.parametrize(
        "path", ["/api/runs/bad%20id", "/api/runs/a/b/c", "/api/runs/x/nope", "/api/runs/"]
    )
    def test_a_malformed_route_is_a_404(self, rig: Rig, path: str) -> None:
        assert rig.call("GET", path)[0] == 404

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("POST", RUNS),
            ("POST", RUN_ONE),
            ("POST", RUN_ONE + "/events"),
            ("GET", RUN_ONE + "/steer"),
            ("GET", RUN_ONE + "/stop"),
            ("GET", RUN_ONE + "/answer"),
            ("POST", ARRIVALS),
            ("GET", SEEN),
        ],
    )
    def test_the_wrong_method_is_a_405(self, rig: Rig, method: str, path: str) -> None:
        assert rig.call(method, path, None if method == "GET" else {})[0] == 405


class TestSteerAndStop:
    def test_a_steer_sends_the_token_and_the_pages_key(self, rig: Rig) -> None:
        run_id = rig.run()
        status, body = rig.call(
            "POST",
            steer_route(run_id),
            {"message": "go left", "idempotency_key": "click-1"},
        )
        assert status == 200
        assert body["state"] == "steered"
        (sent,) = rig.core.steers
        assert sent["run_token"] == rig.core.tokens[run_id]
        assert sent["idempotency_key"] == "click-1"

    def test_a_retry_of_the_same_click_is_one_steer(self, rig: Rig) -> None:
        run_id = rig.run()
        payload = {"message": "go left", "idempotency_key": "click-2"}
        rig.call("POST", steer_route(run_id), payload)
        _, again = rig.call("POST", steer_route(run_id), payload)
        assert again["replayed"] is True

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"message": 3},
            {"message": "x", "idempotency_key": "bad key"},
            {"message": "x", "idempotency_key": 7},
        ],
    )
    def test_a_bad_steer_body_is_a_400_and_sends_nothing(self, rig: Rig, payload: Any) -> None:
        run_id = rig.run()
        assert rig.call("POST", steer_route(run_id), payload)[0] == 400
        assert rig.core.steers == []

    def test_an_empty_message_is_a_declared_400(self, rig: Rig) -> None:
        run_id = rig.run()
        status, body = rig.call("POST", steer_route(run_id), {"message": "  "})
        assert status == 400
        assert body["code"] == control_module.REFUSE_BAD_MESSAGE

    def test_a_stop_cancels_with_the_token(self, rig: Rig) -> None:
        run_id = rig.run()
        status, body = rig.call("POST", stop_route(run_id), {})
        assert status == 200
        assert body["state"] == "stopping"
        assert rig.core.cancels[0]["run_token"] == rig.core.tokens[run_id]

    def test_a_stop_needs_no_body(self, rig: Rig) -> None:
        run_id = rig.run()
        status, _ = rig.built.request("POST", stop_route(run_id), hdrs=rig.built.headers())
        assert status == 200

    def test_a_finished_run_is_a_409(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.lane.book.set_state(run_id, "failed")
        status, body = rig.call("POST", steer_route(run_id), {"message": "x"})
        assert status == 409
        assert body["code"] == control_module.REFUSE_FINISHED

    def test_a_core_that_refuses_is_its_status_and_code(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.core.tokens[run_id] = "another"
        status, body = rig.call("POST", steer_route(run_id), {"message": "x"})
        assert status == 403
        assert body["code"] == "run-refused-by-core"
        assert body["core_code"] == "denied"

    def test_a_stopped_core_is_a_503(self, rig: Rig) -> None:
        run_id = rig.run()
        rig.core.down = True
        status, body = rig.call("POST", stop_route(run_id), {})
        assert status == 503
        assert body["code"] == "run-refused-core-unavailable"


class TestAnswer:
    def _asked(self, rig: Rig, *labels: str) -> tuple[str, str]:
        run_id = rig.run()
        return run_id, rig.core.ask(run_id, 1, QUESTION_TEXT, *labels)

    def test_an_answer_goes_to_the_question_with_the_token_and_a_key(self, rig: Rig) -> None:
        run_id, question = self._asked(rig)
        status, body = rig.call(
            "POST", answer_route(run_id),
            {"question_id": question, "answer": "teal", "idempotency_key": "click-3"},
        )  # fmt: skip
        assert status == 200
        assert body["state"] == "answered"
        assert body["already"] is False
        (sent,) = rig.core.answers
        assert sent["run_token"] == rig.core.tokens[run_id]
        assert sent["idempotency_key"] == "click-3"
        assert sent["answer"] == "teal"

    def test_a_second_answer_reports_answered_and_changes_nothing(self, rig: Rig) -> None:
        run_id, question = self._asked(rig)
        route = answer_route(run_id)
        _, first = rig.call("POST", route, {"question_id": question, "answer": "teal"})
        status, second = rig.call("POST", route, {"question_id": question, "answer": "pink"})
        assert status == 200
        assert second["state"] == "answered"
        assert second["already"] is True
        assert second["first"] == first["first"]
        assert len(rig.core.answers) == 1

    def test_choices_go_as_ids(self, rig: Rig) -> None:
        run_id, question = self._asked(rig, "red", "blue")
        status, _ = rig.call(
            "POST", answer_route(run_id), {"question_id": question, "choice_ids": ["c1"]}
        )
        assert status == 200
        assert rig.core.answers[0]["choice_ids"] == ["c1"]

    def test_what_the_rules_refuse_is_a_400_and_is_not_sent(self, rig: Rig) -> None:
        run_id, question = self._asked(rig, "red")
        status, body = rig.call(
            "POST", answer_route(run_id), {"question_id": question, "choice_ids": ["nope"]}
        )
        assert status == 400
        assert body["code"] == control_module.REFUSE_BAD_ANSWER
        assert rig.core.answers == []

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"question_id": 4, "answer": "x"},
            {"question_id": "", "answer": "x"},
            {"question_id": "q"},
        ],
    )
    def test_a_body_that_is_not_an_answer_is_a_400(self, rig: Rig, payload: Any) -> None:
        run_id = rig.run()
        assert rig.call("POST", answer_route(run_id), payload)[0] == 400
        assert rig.core.answers == []

    def test_a_question_nobody_asked_is_a_404(self, rig: Rig) -> None:
        run_id = rig.run()
        status, body = rig.call("POST", answer_route(run_id), {"question_id": "q", "answer": "x"})
        assert status == 404
        assert body["code"] == control_module.REFUSE_NO_QUESTION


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
