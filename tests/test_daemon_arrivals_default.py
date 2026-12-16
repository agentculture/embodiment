"""The default conversation in the daemon and on its guarded route (owner decision, 2026-12-15).

Through the real daemon: events that name no conversation share one conversation with one
first row, the turn the daemon starts for a second event continues that conversation, the
default is in ``status()["inlet"]`` and in a versioned file in the state directory. Through the
real server and guard: ``GET`` and ``POST /api/arrivals/default`` on the install secret, never
on the inlet's credential, with the sibling routes' refusals and body limit. Credentials are
built at run time from parts.
"""

from __future__ import annotations

import dataclasses
import json
import stat
from pathlib import Path
from typing import Any, Iterator

import pytest

from embodiment.arrivals import default as df
from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from embodiment.daemon import arrival_turns as at
from embodiment.daemon import history
from embodiment.daemon.state import SESSIONS_DIRNAME
from embodiment.http import arrival_default_routes as dr
from embodiment.http import run_routes as rr
from embodiment.http import server as s
from tests import test_daemon_arrival_turns as base
from tests.test_daemon_inlet import INSTALL, Wire, conversations, send

harness = base.harness

CONV_ID = "conversation_id"
EXISTS = "exists"
LIVE = "live"
K_INLET = "inlet"
K_DEFAULT = "default"
ROUTE = dr.ARRIVALS_DEFAULT_ROUTE


def conv_of(world: base.World, event_id: str) -> str:
    return world.store.get(st.relay_key(event_id))[CONV_ID]


class TestInTheDaemon:
    def test_three_events_share_one_listed_conversation(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        for event_id in ("wf-1", "wf-2", "wf-3"):
            send(w, id=event_id)
        shared = {conv_of(w, i) for i in ("wf-1", "wf-2", "wf-3")}
        assert len(shared) == 1
        assert [c["id"] for c in conversations(w)] == list(shared)

    def test_they_have_one_first_row(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        for event_id in ("wf-1", "wf-2", "wf-3"):
            send(w, id=event_id)
        turns = w.app._history().conversation(conv_of(w, "wf-1"))["turns"]
        assert [t["via"] for t in turns] == [history.VIA_EVENT]

    def test_a_second_event_continues_the_conversation_its_turn_replied_in(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, id="wf-1")
        assert w.tick() == at.REPLIED
        send(w, id="wf-2")
        w.h.clear()
        assert w.tick() == at.REPLIED
        (reply,) = w.replies()
        assert reply["conversation"] == conv_of(w, "wf-1")

    def test_that_conversation_keeps_one_first_row_and_both_replies(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, id="wf-1")
        w.tick()
        send(w, id="wf-2")
        w.tick()
        turns = w.app._history().conversation(conv_of(w, "wf-1"))["turns"]
        assert [t["role"] for t in turns] == ["user", "assistant", "assistant"]
        assert len(conversations(w)) == 1

    def test_an_event_naming_the_live_conversation_leaves_the_default(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        send(w, id="wf-1")
        made = conv_of(w, "wf-1")
        send(w, id="wf-2", conversation=w.live())
        assert w.app.controls().arrivals_default_get()[CONV_ID] == made

    def test_a_move_to_the_live_conversation_then_an_event_goes_there(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        live = w.live()
        assert w.app.controls().arrivals_default_move(live)["ok"] is True
        send(w)
        assert conv_of(w, "wf-1") == live

    def test_a_move_to_live_before_any_turn_then_an_event_adds_no_opening_row(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        w.app._ensure_session()  # a fresh "Now": a session, no user turn, so not listed
        assert w.app.controls().arrivals_default_live()["ok"] is True
        send(w)
        live = str(w.app._session.session_id)
        assert conv_of(w, "wf-1") == live
        assert [c["id"] for c in conversations(w)] == []
        assert w.app.status()[K_INLET][K_DEFAULT][LIVE] is True

    def test_a_default_that_was_the_live_one_is_not_live_after_the_session_ends(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        w.live()
        w.app.controls().arrivals_default_live()
        w.app._session = None
        view = w.app.controls().arrivals_default_get()
        assert view[LIVE] is False
        assert view[EXISTS] is True  # it had a turn, so it has a log and is still a past one

    def test_a_live_default_with_no_turns_is_gone_after_a_restart(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        w.app._ensure_session()
        gone = w.app.controls().arrivals_default_live()[CONV_ID]
        w.app._session = None  # what a restart leaves: no live session, and no log for it
        view = w.app.controls().arrivals_default_get()
        assert view[CONV_ID] == gone
        assert view[EXISTS] is False
        send(w)
        assert conv_of(w, "wf-1") != gone
        assert w.app.controls().arrivals_default_get()[CONV_ID] == conv_of(w, "wf-1")

    def test_a_new_default_is_listed_with_the_operators_first_row(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        made = w.app.controls().arrivals_default_new()[CONV_ID]
        (row,) = w.app._history().conversation(made)["turns"]
        assert row["text"] == il.OPERATOR_ROW_TEXT
        assert row["via"] == history.VIA_EVENT

    def test_the_state_file_is_in_the_state_directory(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w)
        path = Path(w.app._state.dir) / df.DEFAULT_NAME
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["version"] == df.FORMAT_VERSION
        assert saved[K_DEFAULT][CONV_ID] == conv_of(w, "wf-1")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_status_shows_the_default_and_its_counts(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        send(w, id="wf-1")
        send(w, id="wf-2")
        block = w.app.status()[K_INLET][K_DEFAULT]
        assert block[CONV_ID] == conv_of(w, "wf-1")
        assert block[EXISTS] is True
        assert block["sent_to_default"] == 2
        assert block["defaults_created"] == 1

    def test_status_with_no_default(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        block = w.app.status()[K_INLET][K_DEFAULT]
        assert block[CONV_ID] is None
        assert block[EXISTS] is False


# ── the guarded route ──────────────────────────────────────────────────────────────────


@pytest.fixture
def wire(harness: Any, tmp_path: Path) -> Iterator[Wire]:
    built = Wire(base._world(harness, tmp_path))
    try:
        yield built
    finally:
        built.server.shutdown(2.0)


def call(wire: Wire, method: str, body: Any = None, raw: Any = None) -> tuple[int, Any]:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    return wire.request(method, ROUTE, data, credential=INSTALL)


class TestTheRoute:
    def test_get_with_no_default(self, wire: Wire) -> None:
        assert call(wire, "GET") == (200, {"ok": True, CONV_ID: None, EXISTS: False, LIVE: False})

    def test_post_new_answers_the_new_default(self, wire: Wire) -> None:
        status, body = call(wire, "POST", {"new": True})
        assert status == 200
        assert body[EXISTS] is True
        assert call(wire, "GET")[1][CONV_ID] == body[CONV_ID]

    def test_post_move_answers_the_moved_default(self, wire: Wire) -> None:
        live = wire.world.live()
        assert call(wire, "POST", {CONV_ID: live}) == (
            200,
            {"ok": True, CONV_ID: live, EXISTS: True, LIVE: True},
        )

    def test_post_live_moves_to_the_live_conversation_and_says_so(self, wire: Wire) -> None:
        live = wire.world.live()
        assert call(wire, "POST", {"live": True}) == (
            200,
            {"ok": True, CONV_ID: live, EXISTS: True, LIVE: True},
        )
        assert call(wire, "GET")[1][LIVE] is True

    def test_live_is_false_after_a_move_elsewhere(self, wire: Wire) -> None:
        wire.world.live()
        call(wire, "POST", {"live": True})
        made = call(wire, "POST", {"new": True})[1]
        assert made[LIVE] is False
        assert call(wire, "GET")[1][LIVE] is False

    def test_post_live_with_no_live_conversation_is_a_declared_404(self, wire: Wire) -> None:
        status, body = call(wire, "POST", {"live": True})
        assert status == 404
        assert body["code"] == il.ARRIVALS_DEFAULT_MISSING_CODE
        assert call(wire, "GET")[1][CONV_ID] is None

    def test_the_inlet_credential_cannot_move_to_live(self, wire: Wire) -> None:
        wire.world.live()
        status, _ = wire.request("POST", ROUTE, json.dumps({"live": True}).encode())
        assert status == 401
        assert call(wire, "GET")[1][CONV_ID] is None

    def test_a_move_to_a_missing_conversation_is_a_declared_404(self, wire: Wire) -> None:
        status, body = call(wire, "POST", {CONV_ID: "nobody-has-this"})
        assert status == 404
        assert body["code"] == il.ARRIVALS_DEFAULT_MISSING_CODE
        assert body["error"]["code"] == il.ARRIVALS_DEFAULT_MISSING_CODE

    def test_a_move_to_an_agent_conversation_is_a_declared_409(self, wire: Wire) -> None:
        """A conversation another agent holds over the mesh is never the events' default: an
        arrival turn there would write into the session the mesh lane answers that agent
        from (review finding 9). Its log names the agent on its rows."""
        sessions = Path(wire.world.app._state.dir) / SESSIONS_DIRNAME
        sessions.mkdir(parents=True, exist_ok=True)
        rows = [
            {"role": "user", "text": "hello", "ts": 1.0, "via": "mesh", "mesh_agent": "agent-a"},
            {"role": "assistant", "text": "hi", "ts": 2.0},
        ]
        (sessions / "agent-conv.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )
        made = call(wire, "POST", {"new": True})[1][CONV_ID]
        status, body = call(wire, "POST", {CONV_ID: "agent-conv"})
        assert status == 409
        assert body["code"] == il.ARRIVALS_DEFAULT_AGENT_CODE
        assert call(wire, "GET")[1][CONV_ID] == made

    def test_it_leaves_the_default_unchanged(self, wire: Wire) -> None:
        made = call(wire, "POST", {"new": True})[1][CONV_ID]
        call(wire, "POST", {CONV_ID: "nobody-has-this"})
        assert call(wire, "GET")[1][CONV_ID] == made

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"new": False},
            {"new": "yes"},
            {"live": False},
            {"live": "yes"},
            {"live": 1},
            {"live": True, "new": True},
            {"live": True, CONV_ID: "a"},
            {CONV_ID: 5},
            {CONV_ID: "has space"},
            {CONV_ID: "a", "new": True},
            {"conversation": "a"},
            ["new"],
        ],
    )
    def test_a_body_of_neither_form_is_400(self, wire: Wire, body: Any) -> None:
        status, answer = call(wire, "POST", body)
        assert status == 400
        assert answer["code"] == rr.RUNS_BAD_REQUEST_CODE

    def test_a_body_that_is_not_json_is_400(self, wire: Wire) -> None:
        assert call(wire, "POST", raw=b"{not json")[0] == 400

    def test_a_body_over_the_limit_is_413(self, wire: Wire) -> None:
        big = json.dumps({CONV_ID: "x" * (dr.DEFAULT_BODY_MAX_BYTES + 1)}).encode()
        status, body = call(wire, "POST", raw=big)
        assert status == 413
        assert body["code"] == s.BODY_TOO_LARGE_CODE

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_another_method_is_405(self, wire: Wire, method: str) -> None:
        assert call(wire, method)[0] == 405

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_the_inlet_credential_opens_neither_method(self, wire: Wire, method: str) -> None:
        body = json.dumps({"new": True}).encode() if method == "POST" else None
        status, _ = wire.request(method, ROUTE, body)  # the Wire's default is the inlet's
        assert status == 401

    def test_the_inlet_credential_changes_nothing(self, wire: Wire) -> None:
        wire.request("POST", ROUTE, json.dumps({"new": True}).encode())
        assert call(wire, "GET")[1][CONV_ID] is None

    def test_no_credential_is_401(self, wire: Wire) -> None:
        status, _ = wire.request("GET", ROUTE, None, credential=None)
        assert status == 401


class TestUnbound:
    def test_without_the_controls_it_is_a_declared_503(
        self, harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w = base._world(harness, tmp_path)
        unbound = dataclasses.replace(w.app.controls(), arrivals_default_get=None)
        monkeypatch.setattr(w.app, "controls", lambda: unbound)
        built = Wire(w)
        try:
            status, body = call(built, "GET")
        finally:
            built.server.shutdown(2.0)
        assert status == 503
        assert body["code"] == il.ARRIVALS_DEFAULT_NOT_CONFIGURED_CODE


class TestTheAgentQuestion:
    """``inlet_host.agent_conversation``: open on the mesh, or named by its log; else not."""

    def test_open_on_the_mesh(self, tmp_path: Path) -> None:
        from embodiment.daemon import inlet_host

        nothing = history.ConversationHistory(tmp_path)
        assert inlet_host.agent_conversation(nothing, lambda _c: object(), "c1") is True
        assert inlet_host.agent_conversation(nothing, lambda _c: None, "c1") is False

    def test_a_log_of_the_operators_is_not_an_agents(self, tmp_path: Path) -> None:
        from embodiment.daemon import inlet_host

        (tmp_path / "op.jsonl").write_text(
            json.dumps({"role": "user", "text": "hi", "ts": 1.0}) + "\n", encoding="utf-8"
        )
        listed = history.ConversationHistory(tmp_path)
        assert inlet_host.agent_conversation(listed, lambda _c: None, "op") is False
