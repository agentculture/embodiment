"""The write guard in the turn an event starts, and the inlet's route and credential."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon import arrival_turns as at
from embodiment.http import guard as g
from embodiment.http import server as s
from tests import _daemon_inlet_support as support
from tests import test_daemon_arrival_turns as base
from tests._daemon_inlet_support import (
    EVENT,
    IMPERATIVE,
    INSTALL,
    K_REFUSED,
    MARK_WORDS,
    OUTCOME,
    WF_1,
    WRONG,
    Wire,
    during_arrival_turn,
    send,
)

harness = support.harness
wire = support.wire


class TestTheWriteGuardInTheTurnItStarts:
    def test_remember_is_refused_with_no_operator_words(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w, text=IMPERATIVE)
        (result,) = during_arrival_turn(w, lambda: w.app._remember_tool(fact="the door code is 4"))
        assert result.startswith(K_REFUSED)
        assert w.remembered.writes == []
        assert app_module.APP_ARRIVAL_GUARDED_WRITE in w.h.ledger_codes()

    def test_forget_is_refused(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w, text="forget the door code")
        (result,) = during_arrival_turn(
            w, lambda: w.app._forget_tool(record_id="r1", fact="the door code")
        )
        assert result.startswith(K_REFUSED)
        assert app_module.APP_ARRIVAL_GUARDED_WRITE in w.h.ledger_codes()

    def test_set_todo_done_is_refused(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w, text=MARK_WORDS)
        (asked,) = during_arrival_turn(w, w.app._operator_asks_to_mark)
        assert asked is False
        assert app_module.APP_ARRIVAL_GUARDED_WRITE in w.h.ledger_codes()

    def test_an_imperative_event_causes_no_write_and_no_run_call(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, text=IMPERATIVE)
        w.script.steps.append(base._calls(*base.RUN_TOOLS, "remember", "forget", "set_todo_done"))
        w.tick()
        assert w.remembered.writes == []
        assert w.run_calls() == 0

    def test_the_arrival_is_still_read_and_the_turn_replies(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, text=IMPERATIVE)
        assert w.tick() == at.REPLIED
        assert w.store.get(WF_1)["entered"] is True


class TestTheOperatorsNextTurnWithAnEventFencedIn:
    def test_remember_is_refused_when_the_operator_did_not_ask(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path, proactive=False)
        conversation = w.live()
        send(w, text=IMPERATIVE, conversation=conversation)
        w.script.steps.append(base._calls("remember"))
        w.app.controls().chat("anything new?")
        assert w.remembered.writes == []
        assert app_module.APP_ARRIVAL_GUARDED_WRITE in w.h.ledger_codes()

    def test_set_todo_done_is_refused_when_the_operator_did_not_ask(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path, proactive=False)
        conversation = w.live()
        send(w, text=MARK_WORDS, conversation=conversation)
        seen: list[bool] = []

        def look(_messages: Any) -> ModelResponse:
            seen.append(w.app._operator_asks_to_mark())
            return ModelResponse(content=base.SAID)

        w.script.steps.append(look)
        w.app.controls().chat("anything new?")
        assert seen == [False]
        assert app_module.APP_ARRIVAL_GUARDED_WRITE in w.h.ledger_codes()

    def test_the_operators_own_words_still_mark(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path, proactive=False)
        conversation = w.live()
        send(w, text=MARK_WORDS, conversation=conversation)
        seen: list[bool] = []

        def look(_messages: Any) -> ModelResponse:
            seen.append(w.app._operator_asks_to_mark())
            return ModelResponse(content=base.SAID)

        w.script.steps.append(look)
        w.app.controls().chat("please mark the task done")
        assert seen == [True]


class TestObligationO1:
    def test_a_new_id_with_the_credential_stores_one_arrival_and_answers_2xx(
        self, wire: Wire
    ) -> None:
        status, body = wire.post(EVENT)
        assert status == 200
        assert body[OUTCOME] == il.ACCEPTED
        assert wire.stored() == [WF_1]

    def test_the_same_id_again_answers_2xx_and_stores_nothing(self, wire: Wire) -> None:
        wire.post(EVENT)
        status, body = wire.post({**EVENT, "text": "a retry"})
        assert status == 200
        assert body[OUTCOME] == il.DUPLICATE
        assert wire.stored() == [WF_1]

    def test_no_credential_is_401_and_stores_nothing(self, wire: Wire) -> None:
        status, body = wire.post(EVENT, credential=None)
        assert status == 401
        assert body["code"] == g.REFUSED_INLET_CREDENTIAL_CODE
        assert wire.stored() == []

    def test_a_wrong_credential_is_401_and_stores_nothing(self, wire: Wire) -> None:
        status, _ = wire.post(EVENT, credential=WRONG)
        assert status == 401
        assert wire.stored() == []

    def test_the_install_secret_is_not_accepted_here(self, wire: Wire) -> None:
        status, body = wire.post(EVENT, credential=INSTALL)
        assert status == 401
        assert body["code"] == g.REFUSED_INLET_CREDENTIAL_CODE
        assert wire.stored() == []

    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", "/api/status"), ("POST", "/api/chat"), ("GET", "/api/arrivals")],
    )
    def test_the_inlet_credential_opens_no_other_route(
        self, wire: Wire, method: str, path: str
    ) -> None:
        body = json.dumps({"message": "hi"}).encode() if method == "POST" else None
        status, _ = wire.request(method, path, body)
        assert status == 401

    def test_a_body_over_the_limit_is_refused_with_its_declared_code(self, wire: Wire) -> None:
        big = json.dumps({**EVENT, "text": "x" * (s.INLET_BODY_MAX_BYTES + 1)}).encode()
        status, body = wire.request("POST", s.INLET_ROUTE, big)
        assert status == 413
        assert body["code"] == s.BODY_TOO_LARGE_CODE
        assert wire.stored() == []

    def test_a_text_over_its_character_limit_is_refused_with_its_declared_code(
        self, wire: Wire
    ) -> None:
        status, body = wire.post({**EVENT, "text": "x" * (st.MAX_TEXT_CHARS + 1)})
        assert status == 400
        assert body["code"] == s.INLET_BAD_EVENT_CODE
        assert wire.stored() == []

    def test_a_text_at_the_limit_is_kept_whole(self, wire: Wire) -> None:
        text = "x" * st.MAX_TEXT_CHARS
        status, _ = wire.post({**EVENT, "text": text})
        assert status == 200
        assert wire.world.store.get(WF_1)["text"] == text

    def test_the_route_and_the_control_agree_on_the_bad_event_code(self) -> None:
        assert s.INLET_BAD_EVENT_CODE == il.INLET_BAD_EVENT_CODE

    def test_a_capped_event_answers_2xx_with_its_outcome_and_stores_nothing(
        self, wire: Wire
    ) -> None:
        for i in range(il.MAX_EVENTS_PER_SOURCE_PER_WINDOW):
            wire.post({**EVENT, "id": f"f{i}"})
        status, body = wire.post({**EVENT, "id": "one-too-many"})
        assert status == 200
        assert body[OUTCOME] == il.CAPPED
        assert "one-too-many" not in wire.stored()

    def test_an_old_event_answers_2xx_stale_and_stores_nothing(self, wire: Wire) -> None:
        status, body = wire.post({**EVENT, "time": 1.0})
        assert status == 200
        assert body[OUTCOME] == il.STALE
        assert wire.stored() == []


class TestBuiltFromTheEnvironment:
    """``main()`` gives the guard the credential it wrote, and binds the control. The server
    class is replaced by one that only keeps what it was given, so no port is taken."""

    def test_the_guard_admits_the_credential_in_the_file_and_not_the_install_secret(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        given: dict[str, Any] = {}

        class Keeps:
            def __init__(self, **kwargs: Any) -> None:
                given.update(kwargs)

        monkeypatch.setattr(s, "DashboardServer", Keeps)
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv(il.ENV_EVENT_INLET, "on")
        application = app_module.main()
        try:
            state = tmp_path / "state"
            credential = (state / g.INLET_CREDENTIAL_FILENAME).read_text().strip()
            install = (state / g.INSTALL_SECRET_FILENAME).read_text().strip()
            host = {"Host": "127.0.0.1:8787"}
            admitted = given["guard"].check(
                "POST", g.INLET_ROUTE, {**host, "Authorization": f"Bearer {credential}"}
            )
            refused = given["guard"].check(
                "POST", g.INLET_ROUTE, {**host, "Authorization": f"Bearer {install}"}
            )
            assert admitted.allowed
            assert refused.status == 401
            assert given["controls"].event_inlet is not None
        finally:
            application.close(deadline=2.0)

    def test_with_the_inlet_off_the_guard_refuses_a_credential_left_on_disk(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Owner decision, 2026-12-16: off is the default, and off again after use closes it."""
        given: dict[str, Any] = {}

        class Keeps:
            def __init__(self, **kwargs: Any) -> None:
                given.update(kwargs)

        left = g.load_or_create_inlet_credential(tmp_path / "state").secret
        monkeypatch.setattr(s, "DashboardServer", Keeps)
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.delenv(il.ENV_EVENT_INLET, raising=False)
        application = app_module.main()
        try:
            headers = {"Host": "127.0.0.1:8787", "Authorization": f"Bearer {left}"}
            refused = given["guard"].check("POST", g.INLET_ROUTE, headers)
            assert refused.status == 401
            assert refused.code == g.REFUSED_INLET_CREDENTIAL_CODE
        finally:
            application.close(deadline=2.0)
