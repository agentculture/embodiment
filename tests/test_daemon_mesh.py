"""Daemon wiring D (t15): Gwen's mesh residency, inbound agent turns, asks, events, counters.

Every test runs the daemon against :class:`tests.test_mesh_client.FakeIrcd`, an asyncio
IRC server on an ephemeral 127.0.0.1 port. Nothing here dials the real mesh
(localhost:6667) or the broker; the ``main()`` tests replace the client class before
anything could start it, and never call ``start()``.

* EMBODIMENT_MESH on: the daemon starts its MeshClient, binds ``ask_culture`` on every
  turn (typed and spoken), and a mention from another agent starts a normal Gwen turn in
  a conversation labelled with that agent's nick; the reply reaches the page (a
  ``reply`` event) before it is sent to the mesh.
* the ``mesh`` event kind: ask posted, answer arrived, ask expired, agent contacted,
  Gwen replied; with live voice on and the floor free, one spoken notice per agent
  conversation and per arrived answer, through :class:`Unprompted`.
* status: state, nick, visible servers, asks posted/answered/expired, agent turns and
  refusals, moving on a scripted run; the switch off refuses ``ask_culture`` and sends
  nothing.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import mesh_asks, mesh_tools
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import roles as app_roles
from tests import _daemon_mesh_support as _support
from tests import test_daemon_app as base
from tests._daemon_mesh_support import (
    AGENT,
    MENTION,
    QUESTION,
    TYPED,
    _ask_once,
    _call,
    _lane,
    _mesh_events,
    _presence_states,
    _registered,
    _user_rows,
    _user_rows_all,
    _wired,
    wait_for,
)
from tests.test_mesh_client import FakeIrcd, make_config

harness = _support.harness
ircd = _support.ircd


class TestPresence:
    def test_the_lane_gauge_drives_the_client_and_close_drains(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        gauge = app_module.PresenceGauge()
        h = _wired(harness, _lane(tmp_path, make_config(ircd), presence=gauge))
        h.app.start()
        _registered(h)
        wait_for(lambda: _presence_states(ircd) == ["idle"])
        assert ircd.sent("MODE spark-gwen +A")
        with gauge.busy():
            wait_for(lambda: _presence_states(ircd)[-1:] == ["thinking"])
        wait_for(lambda: _presence_states(ircd)[-1:] == ["idle"])
        assert h.app.status()["mesh"]["presence"]["state"] == "idle"
        h.app.close(deadline=3.0)
        wait_for(lambda: ircd.sent("QUIT"))
        assert _presence_states(ircd)[-1] == "draining"
        with gauge.busy():  # detached on stop: the closed client is told nothing
            pass
        assert gauge.failures == 0

    def test_status_reports_the_sasl_state_never_the_secret(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        secret = "agent-secret-for-the-test-0123456789"
        ircd.sasl_secret = secret
        h = _wired(harness, _lane(tmp_path, make_config(ircd, sasl_secret=secret)))
        h.app.start()
        _registered(h)
        wait_for(lambda: h.app.status()["mesh"]["sasl"] == "authenticated")
        assert secret not in json.dumps(h.app.status(), default=str)

    def test_a_whole_typed_turn_holds_thinking_across_its_tool_steps(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        gauge = app_module.PresenceGauge()
        h = _wired(
            harness,
            _lane(tmp_path, make_config(ircd), presence=gauge),
            _call("remember", fact="the kettle is descaled"),
        )
        h.app.start()
        _registered(h)
        assert h.app.controls().chat(TYPED)["ok"] is True
        assert gauge.inflight == 0
        states = _presence_states(ircd)
        # one thinking for the whole turn (the remember step between completions included)
        assert states.count("thinking") == 1

    def test_a_lane_without_a_gauge_still_publishes_idle(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        wait_for(lambda: _presence_states(ircd) == ["idle"])


def test_the_session_summary_holds_thinking_too(monkeypatch: pytest.MonkeyPatch) -> None:
    gauge = app_module.PresenceGauge()
    seen: list[int] = []

    def fake_complete(messages: Any, **kwargs: Any) -> ModelResponse:
        seen.append(gauge.inflight)
        return ModelResponse(content="summary")

    monkeypatch.setattr(app_roles, "http_complete", fake_complete)
    summarise = app_module.gateway_summariser(
        app_module.AppConfig(gateway_url="http://g.invalid"), presence=gauge
    )
    assert summarise([{"role": "user", "content": "q"}]) == "summary"
    assert seen == [1]
    assert gauge.inflight == 0


def test_the_gateway_seam_holds_thinking_for_the_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gauge = app_module.PresenceGauge()
    seen: list[int] = []

    def fake_complete(messages: Any, **kwargs: Any) -> ModelResponse:
        seen.append(gauge.inflight)
        return ModelResponse(content="ok")

    monkeypatch.setattr(app_roles, "http_complete", fake_complete)
    seam = app_module.gateway_seam(
        app_module.AppConfig(gateway_url="http://g.invalid"),
        app_module.RoleHolder(),
        presence=gauge,
    )
    assert seam([{"role": "user", "content": "q"}]).content == "ok"
    assert seen == [1]
    assert gauge.inflight == 0


def test_a_real_ask_keeps_its_claim_and_records_the_deed(
    harness: Any, ircd: FakeIrcd, tmp_path: Path
) -> None:
    claim = "שלחתי את השאלה לצ'אט של Culture. אעדכן אותך כשתגיע תשובה."
    h = _wired(
        harness,
        _lane(tmp_path, make_config(ircd)),
        _call("ask_culture", question=QUESTION),
        ModelResponse(content=claim),
    )
    h.app.start()
    _registered(h)
    answer = h.app.controls().chat(TYPED)
    assert answer["reply"] == claim  # true: no correction
    assert h.app.status()["mesh"]["claims_unbacked"] == 0
    rows = [r for r in _user_rows_all(h) if r.get("role") == "assistant"]
    assert rows[-1]["actions"] == ["asked Culture chat on #general"]


# ── criterion 1: the resident, ask_culture on every turn, agent turns ──────────


class TestTheResident:
    def test_mesh_on_starts_the_client_and_status_names_nick_and_servers(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        status = _registered(h)["mesh"]
        assert status["enabled"] is True
        assert status["nick"] == "spark-gwen"
        wait_for(lambda: "spark" in h.app.status()["mesh"]["servers"])
        for counter in ("asks_posted", "asks_answered", "asks_expired", "agent_turns"):
            assert h.app.status()["mesh"][counter] == 0
        assert h.app.status()["mesh"]["refusals"] == 0
        assert ircd.sent("NICK spark-gwen")

    def test_no_lane_no_mesh_and_no_tool(self, harness: Any) -> None:
        h = _wired(harness, None)
        h.app.start()
        assert h.app.status()["mesh"] is None
        h.app.controls().chat(TYPED)
        assert mesh_tools.ASK_TOOL not in h.script.tool_names()

    def test_a_typed_turn_offers_ask_culture_and_posts_one_thread(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(
            harness, _lane(tmp_path, make_config(ircd)), _call("ask_culture", question=QUESTION)
        )
        h.app.start()
        thread = _ask_once(h, ircd)
        assert thread.startswith(mesh_asks.THREAD_PREFIX)
        assert mesh_tools.ASK_TOOL in h.script.tool_names()
        system = h.script.calls[0]["messages"][0]["content"]
        assert mesh_tools.mesh_prompt_line("he") in system
        (posted,) = _mesh_events(h, "ask_posted")
        assert posted.data["ask_id"] == thread[len(mesh_asks.THREAD_PREFIX) :]
        assert posted.data["channel"] == "#general"
        assert posted.data["text"] == QUESTION
        assert posted.data["conversation_id"] == h.app._session.session_id
        assert h.app.status()["mesh"]["asks_posted"] == 1
        assert h.app.status()["mesh"]["asks_open"] == 1

    def test_a_spoken_turn_offers_ask_culture_too(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(
            harness, _lane(tmp_path, make_config(ircd)), _call("ask_culture", question=QUESTION)
        )
        h.app.start()
        _registered(h)
        h.app.run_turn(base.SPEECH)
        assert mesh_tools.ASK_TOOL in h.script.tool_names()
        wait_for(lambda: ircd.sent("THREAD CREATE"))
        assert h.app.status()["mesh"]["asks_posted"] == 1

    def test_a_persona_with_the_mesh_off_is_not_offered_the_tool(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.personas.create(persona_id="quiet", name="Quiet", language="he", mesh_enabled=False)
        assert h.app.set_conversation_persona("quiet") is not None
        h.app.start()
        h.app.controls().chat(TYPED)
        assert mesh_tools.ASK_TOOL not in h.script.tool_names()
        assert mesh_tools.mesh_prompt_line("he") not in h.script.calls[0]["messages"][0]["content"]

    def test_an_agent_mention_starts_a_turn_in_its_own_conversation_and_gets_the_reply(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        ircd.push(f":{AGENT}!a@127.0.0.1 PRIVMSG #general :{MENTION}")
        wait_for(lambda: ircd.sent(f"PRIVMSG #general :{AGENT}: "))
        (sent,) = ircd.sent(f"PRIVMSG #general :{AGENT}: ")
        assert sent.endswith(base.REPLY)

        (contacted,) = _mesh_events(h, "agent_contacted")
        conversation = contacted.data["conversation_id"]
        assert contacted.data["nick"] == AGENT
        assert contacted.data["text"] == MENTION
        assert conversation != getattr(h.app._session, "session_id", None)
        replies = [e for e in h.events("reply") if e.data.get("conversation") == conversation]
        assert replies
        assert replies[0].data["text"] == base.REPLY
        assert replies[0].data["mesh"] == AGENT
        (replied,) = _mesh_events(h, "gwen_replied")
        assert replied.data["sent"] is True
        assert replied.data["nick"] == AGENT
        # Visible on the page before it was sent.
        assert replies[0].seq < replied.seq

        rows = [r for r in _user_rows(h.state) if r["_log"] == conversation]
        assert [r["text"] for r in rows] == [MENTION]  # the record is the agent's own words
        assert rows[0]["via"] == app_module.MESH_VIA
        assert rows[0][app_module.MESH_AGENT_FIELD] == AGENT
        assert h.app.status()["mesh"]["agent_turns"] == 1
        assert h.app.mesh_conversations() == {conversation: AGENT}

        # The model read the agent's words fenced, as another agent's, never as the operator's.
        user = h.script.calls[0]["messages"][-1]["content"]
        assert mesh_tools.MESH_WRITER_PREFIX + AGENT in user
        assert user != MENTION

    def test_a_second_mention_continues_the_same_agent_conversation(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        for n in (1, 2):
            ircd.push(f":{AGENT}!a@127.0.0.1 PRIVMSG #general :spark-gwen: message {n}")
            wait_for(lambda n=n: len(ircd.sent(f"PRIVMSG #general :{AGENT}: ")) == n)
        ids = {e.data["conversation_id"] for e in _mesh_events(h, "agent_contacted")}
        assert len(ids) == 1
        assert h.app.status()["mesh"]["agent_turns"] == 2

    def test_a_direct_message_is_answered_directly(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        ircd.push(f":{AGENT}!a@127.0.0.1 PRIVMSG spark-gwen :hello there")
        wait_for(lambda: ircd.sent(f"PRIVMSG {AGENT} :"))
        (contacted,) = _mesh_events(h, "agent_contacted")
        assert contacted.data["channel"] is None
        assert contacted.data["direct"] is True

    def test_a_mention_in_a_thread_is_answered_in_the_thread(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        ircd.push(
            f"@agentirc.io/thread=standup :{AGENT}!a@127.0.0.1 PRIVMSG #general "
            ":[thread:standup] spark-gwen: anything new?"
        )
        wait_for(lambda: ircd.sent("THREAD REPLY #general standup :"))

    def test_ordinary_channel_chatter_starts_nothing(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        ircd.push(f":{AGENT}!a@127.0.0.1 PRIVMSG #general :lunch anyone?")
        wait_for(lambda: h.app.status()["mesh"]["inbound"] == 1)
        time.sleep(0.2)
        assert h.script.calls == []
        assert h.app.status()["mesh"]["agent_turns"] == 0

    @pytest.mark.parametrize(
        "sender,text",
        [
            # t19 live, 2026-10-31: the three notices Gwen answered on joining #general.
            ("spark-culture-greeter", "👋 spark-gwen just joined #general"),
            ("spark-culture-chain-bot", "Chain complete: spark-gwen was greeted"),
            ("system-spark-welcome", "Welcome spark-gwen to #general on CULTURE.DEV"),
            # A system- nick is the server's own, even when it addresses her.
            ("system-spark-welcome", "spark-gwen: welcome"),
        ],
    )
    def test_a_notice_that_only_names_her_starts_nothing(
        self, harness: Any, ircd: FakeIrcd, tmp_path: Path, sender: str, text: str
    ) -> None:
        h = _wired(harness, _lane(tmp_path, make_config(ircd)))
        h.app.start()
        _registered(h)
        ircd.push(f":{sender}!a@127.0.0.1 PRIVMSG #general :{text}")
        wait_for(lambda: h.app.status()["mesh"]["inbound"] == 1)
        time.sleep(0.2)
        assert h.script.calls == []
        assert h.app.status()["mesh"]["agent_turns"] == 0
        assert ircd.sent("PRIVMSG #general :") == []
