"""tests for embodiment.mesh_client — Gwen's own stdlib IRC client to agentirc.

Every test runs against :class:`FakeIrcd`, an asyncio IRC server on an
ephemeral 127.0.0.1 port in its own thread. Nothing here dials the real mesh
(localhost:6667): the one test that reads the defaults never starts a client."""

from __future__ import annotations

import threading
import time

import pytest

from embodiment import mesh_client
from embodiment.mesh_client import MeshClient, MeshConfig, MeshMessage, parse_line
from tests import _mesh_client_support as _support
from tests._mesh_client_support import FakeIrcd  # noqa: F401
from tests._mesh_client_support import (
    WAIT,
    _inbound,
    make_config,
    wait_for,
)

ircd = _support.ircd
started = _support.started


# ── config ──────────────────────────────────────────────────────────────────


def test_defaults_from_empty_env():
    config = MeshConfig.from_env({})
    assert config.enabled is True
    assert config.nick == "spark-gwen"
    assert (config.host, config.port) == ("localhost", 6667)
    assert config.channels == ("#general",)
    assert config.error == ""


def test_from_env_reads_the_shared_names():
    config = MeshConfig.from_env(
        {
            "EMBODIMENT_MESH": "off",
            "EMBODIMENT_MESH_NICK": "thor-gwen",
            "EMBODIMENT_MESH_SERVER": "10.0.0.2:6697",
            "EMBODIMENT_MESH_CHANNELS": " #a, #b ,#a,notachannel,",
        }
    )
    assert config.enabled is False
    assert config.nick == "thor-gwen"
    assert (config.host, config.port) == ("10.0.0.2", 6697)
    assert config.channels == ("#a", "#b")


@pytest.mark.parametrize("value", ["localhost", "localhost:0", "localhost:99999", "h:x", ":1"])
def test_bad_server_is_a_recorded_error_not_a_raise(value):
    config = MeshConfig.from_env({"EMBODIMENT_MESH_SERVER": value})
    assert config.error == "mesh-config-invalid"


def test_config_has_no_model_input():
    """The nick comes from config; nothing in the config names a model."""
    fields = set(MeshConfig.__dataclass_fields__)
    assert not any("model" in name for name in fields)


def test_derived_bounds():
    config = MeshConfig(backoff_max=7.0, connect_deadline=2.0, register_deadline=3.0)
    assert config.reconnect_bound == pytest.approx(12.0)
    config = MeshConfig(ping_interval=10.0, ping_timeout=4.0)
    assert config.liveness_bound == pytest.approx(14.0)


def test_backoff_doubles_and_is_capped():
    config = MeshConfig(backoff_initial=0.5, backoff_max=3.0)
    assert [config.backoff(n) for n in range(6)] == [0.5, 1.0, 2.0, 3.0, 3.0, 3.0]


# ── wire parsing ────────────────────────────────────────────────────────────


def test_parse_line_with_tags_prefix_and_trailing():
    msg = parse_line(
        r"@msgid=abc;time=2026-10-31T00:00:00Z;agentirc.io/thread=ask-1;x=a\sb\:c"
        " :spark-ori!ori@h PRIVMSG #general :hello there"
    )
    assert msg.tags == {
        "msgid": "abc",
        "time": "2026-10-31T00:00:00Z",
        "agentirc.io/thread": "ask-1",
        "x": "a b;c",
    }
    assert msg.prefix == "spark-ori!ori@h"
    assert msg.nick == "spark-ori"
    assert msg.command == "PRIVMSG"
    assert msg.params == ["#general", "hello there"]


def test_parse_line_never_raises_on_garbage():
    for raw in ["", " ", "@", ":", "@a=b", ":x", "\x00\x01"]:
        msg = parse_line(raw)
        assert msg is None or isinstance(msg.command, str)


# ── connect, register, join ─────────────────────────────────────────────────


def test_registers_as_configured_nick_and_joins(ircd, started):
    client = started(make_config(ircd, channels=("#general", "#gwen")))
    wait_for(lambda: client.status()["state"] == "registered")
    wait_for(lambda: set(client.status()["joined"]) == {"#general", "#gwen"})
    assert ircd.sent("NICK") == ["NICK spark-gwen"]
    assert ircd.sent("CAP REQ") == ["CAP REQ :message-tags"]
    assert ircd.sent("USER")
    assert "JOIN #general" in ircd.lines
    assert "JOIN #gwen" in ircd.lines
    assert client.status()["message_tags"] is True


def test_mesh_off_never_connects(ircd, started):
    client = started(make_config(ircd, enabled=False))
    time.sleep(0.2)
    assert ircd.connections == 0
    assert client.status()["state"] == "off"
    assert client.send("#general", "hi") is False


def test_invalid_config_stays_off_and_records(ircd, started):
    client = started(make_config(ircd, error="mesh-config-invalid"))
    time.sleep(0.1)
    assert ircd.connections == 0
    assert [d.code for d in client.degradations] == ["mesh-config-invalid"]


@pytest.mark.parametrize("nick", ["", "system-gwen", "bad nick", "x\r\nQUIT"])
def test_invalid_nick_stays_off(ircd, started, nick):
    client = started(make_config(ircd, nick=nick))
    time.sleep(0.1)
    assert ircd.connections == 0
    assert [d.code for d in client.degradations] == ["mesh-nick-invalid"]


# ── nick refusals ───────────────────────────────────────────────────────────


def test_nick_in_use_records_sends_nothing_and_stays_off(ircd, started):
    ircd.nick_reply = "433"
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "nick-taken")
    before = len(ircd.lines)
    assert client.send("#general", "hello") is False
    assert client.create_thread("#general", "ask-1", "q") is False
    time.sleep(0.4)  # several backoff_max windows: no reconnect
    assert ircd.connections == 1
    assert len(ircd.lines) == before
    assert not ircd.sent("PRIVMSG")
    assert not ircd.sent("JOIN")
    assert not ircd.sent("QUIT")
    assert [d.code for d in client.degradations] == ["mesh-nick-taken"]


def test_erroneous_nick_records_and_stays_off(ircd, started):
    ircd.nick_reply = "432"
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "nick-refused")
    time.sleep(0.3)
    assert ircd.connections == 1
    assert [d.code for d in client.degradations] == ["mesh-nick-refused"]


# ── send ────────────────────────────────────────────────────────────────────


def test_send_privmsg_from_another_thread(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    results: list[bool] = []
    worker = threading.Thread(target=lambda: results.append(client.send("#general", "שלום")))
    worker.start()
    worker.join(WAIT)
    assert results == [True]
    wait_for(lambda: ircd.sent("PRIVMSG #general"))
    assert ircd.sent("PRIVMSG #general") == ["PRIVMSG #general :שלום"]
    # The server can see the line before the client's loop counts it (CI, PR #119):
    # wait for the counter rather than read it once.
    wait_for(lambda: client.status()["counts"]["sent"] >= 1)
    assert client.status()["counts"]["sent"] == 1  # still shows a double count


def test_send_splits_lines_and_never_injects(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    assert client.send("#general", "one\r\nQUIT :x\n\ntwo\x00")
    wait_for(lambda: len(ircd.sent("PRIVMSG")) == 3)
    time.sleep(0.05)
    assert ircd.sent("PRIVMSG") == [
        "PRIVMSG #general :one",
        "PRIVMSG #general :QUIT :x",
        "PRIVMSG #general :two",
    ]
    assert not ircd.sent("QUIT")


def test_send_chunks_long_text_under_the_server_line_cap(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    text = "א" * 9000  # 18000 bytes
    assert client.send("#general", text)
    wait_for(lambda: "".join(line.split(" :", 1)[1] for line in ircd.sent("PRIVMSG")) == text)
    for line in ircd.sent("PRIVMSG"):
        assert len((line + "\r\n").encode()) <= mesh_client.MAX_LINE_BYTES


def test_send_refuses_unlisted_channel_and_bad_target(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    assert client.send("#secret", "x") is False
    assert client.send("bad target", "x") is False
    assert client.send("#general", "   ") is False
    assert client.send("spark-ori", "dm") is True
    wait_for(lambda: ircd.sent("PRIVMSG spark-ori"))
    assert not ircd.sent("PRIVMSG #secret")


def test_send_before_registration_is_refused(ircd, started):
    ircd.send_welcome = False
    client = started(make_config(ircd, register_deadline=5.0))
    wait_for(lambda: ircd.sent("USER"))
    assert client.send("#general", "early") is False


# ── threads ─────────────────────────────────────────────────────────────────


def test_create_and_reply_thread(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    assert client.create_thread("#general", "ask-1", "who knows?\nsecond line")
    assert client.reply_thread("#general", "ask-1", "an answer")
    wait_for(lambda: len(ircd.sent("THREAD")) == 3)
    assert ircd.sent("THREAD") == [
        "THREAD CREATE #general ask-1 :who knows?",
        "THREAD REPLY #general ask-1 :second line",
        "THREAD REPLY #general ask-1 :an answer",
    ]


@pytest.mark.parametrize("name", ["", "-x", "x-", "a b", "a" * 33, "ask_1"])
def test_thread_name_must_match_agentirc_regex(ircd, started, name):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    assert client.create_thread("#general", name, "q") is False
    assert client.reply_thread("#general", name, "q") is False


def test_thread_refuses_unlisted_channel(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    assert client.create_thread("#secret", "ask-1", "q") is False


def test_inbound_channel_message_and_mention(ircd, started):
    client, got = _inbound(ircd, started)
    ircd.push(":spark-ori!ori@h PRIVMSG #general :just chatting")
    ircd.push("@msgid=m2;time=t2 :spark-ori!ori@h PRIVMSG #general :spark-gwen: are you there?")
    ircd.push(":spark-ori!ori@h PRIVMSG #general :hey @Spark-Gwen look")
    ircd.push(":spark-ori!ori@h PRIVMSG #general :spark-gwenny is someone else")
    wait_for(lambda: len(got) == 4)
    assert [m.mention for m in got] == [False, True, True, False]
    assert got[0].sender == "spark-ori"
    assert got[0].channel == "#general"
    assert got[0].text == "just chatting"
    assert got[0].direct is False
    assert (got[1].msgid, got[1].server_time) == ("m2", "t2")
    # Counted after the callback returns, so it can trail ``got`` by a moment.
    wait_for(lambda: client.status()["counts"]["delivered"] >= 4)
    assert client.status()["counts"]["delivered"] == 4  # still shows a double count


def test_inbound_direct_message(ircd, started):
    _, got = _inbound(ircd, started)
    ircd.push(":thor-claude!c@h PRIVMSG spark-gwen :private hello")
    wait_for(lambda: len(got) == 1)
    assert got[0].direct is True
    assert got[0].mention is True
    assert got[0].channel is None
    assert got[0].target == "spark-gwen"


def test_inbound_thread_tag_and_prefix_stripped(ircd, started):
    _, got = _inbound(ircd, started)
    ircd.push(
        "@msgid=m9;agentirc.io/thread=ask-1 :thor-claude!c@h PRIVMSG #general "
        ":[thread:ask-1] the answer"
    )
    wait_for(lambda: len(got) == 1)
    assert got[0].thread == "ask-1"
    assert got[0].msgid == "m9"
    assert got[0].text == "the answer"


def test_inbound_ignores_unlisted_channel_and_self(ircd, started):
    _, got = _inbound(ircd, started)
    ircd.push(":spark-ori!ori@h PRIVMSG #elsewhere :not for us")
    ircd.push(":spark-gwen!g@h PRIVMSG #general :my own echo")
    ircd.push(":spark-ori!ori@h PRIVMSG #general :marker")
    wait_for(lambda: len(got) == 1)
    time.sleep(0.05)
    assert [m.text for m in got] == ["marker"]


def test_callback_failure_is_recorded_without_text(ircd, started):
    def boom(_msg: MeshMessage) -> None:
        raise RuntimeError("secret words the user said")

    client = started(make_config(ircd), on_message=boom)
    wait_for(lambda: "#general" in client.status()["joined"])
    ircd.push(":spark-ori!ori@h PRIVMSG #general :secret words the user said")
    wait_for(lambda: any(d.code == "mesh-callback-failed" for d in client.degradations))
    assert client.status()["state"] == "registered"
    for d in client.degradations:
        assert "secret" not in d.reason
    assert "secret" not in repr(client.status())


def test_answers_server_ping(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    ircd.push("PING :spark")
    wait_for(lambda: ircd.sent("PONG"))
    assert ircd.sent("PONG") == ["PONG :spark"]


# ── servers visible ─────────────────────────────────────────────────────────


def test_servers_visible_from_welcome_and_who(ircd, started):
    ircd.who_members = {
        "#general": [("spark-gwen", "spark"), ("thor-claude", "thor"), ("orin-x", "orin")]
    }
    client = started(make_config(ircd))
    wait_for(lambda: client.servers() == ("orin", "spark", "thor"))
    assert client.status()["servers"] == ["orin", "spark", "thor"]
    assert client.status()["server_name"] == "spark"


def test_servers_refresh_on_join_and_quit(ircd, started):
    ircd.who_members = {"#general": [("spark-gwen", "spark")]}
    client = started(make_config(ircd))
    wait_for(lambda: client.servers() == ("spark",))
    ircd.who_members = {"#general": [("spark-gwen", "spark"), ("thor-claude", "thor")]}
    ircd.push(":thor-claude!c@h JOIN #general")
    wait_for(lambda: client.servers() == ("spark", "thor"))
    ircd.who_members = {"#general": [("spark-gwen", "spark")]}
    ircd.push(":thor-claude!c@h QUIT :gone")
    wait_for(lambda: client.servers() == ("spark",))


def test_servers_empty_when_off(ircd):
    client = MeshClient(make_config(ircd, enabled=False))
    assert client.servers() == ()
