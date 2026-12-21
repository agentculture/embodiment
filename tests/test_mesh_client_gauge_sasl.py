"""Part of the ``test_mesh_client`` suite: gauge sasl.

Split from ``tests/test_mesh_client.py``; helpers in ``tests/_mesh_client_support.py``.
"""

from __future__ import annotations

import threading
import time

import pytest

from embodiment import mesh_client as mc
from embodiment.mesh_client import MeshClient, MeshConfig
from tests import _mesh_client_support as _support
from tests._mesh_client_support import (
    SECRET,
    _Recorder,
    make_config,
    wait_for,
)

ircd = _support.ircd
started = _support.started


def test_gauge_tells_the_client_while_holding_its_lock():
    gauge = mc.PresenceGauge()
    held: list[bool] = []

    class Client:
        def set_presence(self, state: str) -> bool:
            held.append(gauge._lock.locked())
            return True

    gauge.attach(Client())
    with gauge.busy():
        pass
    assert held == [True, True, True]


def test_gauge_edges_from_many_threads_end_on_the_true_state():
    gauge = mc.PresenceGauge()
    rec = _Recorder()
    gauge.attach(rec)

    def work() -> None:
        for _ in range(200):
            with gauge.busy():
                pass

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert gauge.inflight == 0
    assert rec.states[-1] == "idle"
    # strictly alternating: every edge was told in the order it happened
    assert all(a != b for a, b in zip(rec.states[1:], rec.states[2:]))


def test_without_a_secret_the_wire_is_unchanged(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.state == "registered")
    assert ircd.lines[:4] == [
        "CAP REQ :message-tags",
        "NICK spark-gwen",
        "USER gwen 0 * :Gwen",
        "CAP END",
    ]
    assert not ircd.sent("AUTHENTICATE")
    assert client.sasl_state == "off"


def test_a_secret_logs_in_before_registration(ircd, started):
    ircd.sasl_secret = SECRET
    client = started(make_config(ircd, sasl_secret=SECRET))
    wait_for(lambda: client.state == "registered")
    assert client.sasl_state == "authenticated"
    assert client.status()["sasl"] == "authenticated"
    assert ircd.lines[:3] == ["CAP LS 302", "NICK spark-gwen", "USER gwen 0 * :Gwen"]
    order = [line.split(" :")[0] for line in ircd.lines]
    assert order.index("AUTHENTICATE PLAIN") < order.index("CAP END")
    assert "CAP REQ :sasl message-tags" in ircd.lines
    assert client.status()["message_tags"] is True
    wait_for(lambda: ircd.sent("JOIN "))


def test_the_payload_is_nul_nick_nul_secret(ircd, started):
    import base64

    ircd.sasl_secret = SECRET
    client = started(make_config(ircd, sasl_secret=SECRET))
    wait_for(lambda: client.state == "registered")
    assert base64.b64decode(ircd.payloads[0]) == b"\0spark-gwen\0" + SECRET.encode()


def test_a_wrong_secret_is_permanent_and_never_retried(ircd, started):
    ircd.sasl_secret = "the-real-one"
    client = started(make_config(ircd, sasl_secret="a-stale-one"))
    wait_for(lambda: client.state == "sasl-refused")
    assert client.sasl_state == "refused"
    assert any(d.code == "mesh-sasl-refused" for d in client.degradations)
    time.sleep(0.4)  # backoff_max is 0.2: a retry would have connected again
    assert ircd.connections == 1


@pytest.mark.parametrize("numeric", ["902", "905", "908"])
def test_each_permanent_numeric_stops_the_lane(ircd, started, numeric):
    ircd.sasl_secret = SECRET
    ircd.sasl_numeric = numeric
    client = started(make_config(ircd, sasl_secret=SECRET))
    wait_for(lambda: client.state == "sasl-refused")
    assert ircd.connections == 1


def test_an_abort_is_retried(ircd, started):
    ircd.sasl_secret = SECRET
    ircd.sasl_numeric = "906"
    client = started(make_config(ircd, sasl_secret=SECRET))
    wait_for(lambda: ircd.connections >= 2)
    assert any(d.code == "mesh-sasl-aborted" for d in client.degradations)
    ircd.sasl_numeric = ""
    wait_for(lambda: client.state == "registered")
    assert client.sasl_state == "authenticated"


def test_a_server_without_sasl_is_joined_as_before_and_recorded(ircd, started):
    ircd.offer_sasl = False
    client = started(make_config(ircd, sasl_secret=SECRET))
    wait_for(lambda: client.state == "registered")
    assert client.sasl_state == "unavailable"
    assert any(d.code == "mesh-sasl-unavailable" for d in client.degradations)
    assert not ircd.sent("AUTHENTICATE")


def test_a_multi_line_cap_ls_is_read_whole(ircd, started):
    ircd.sasl_secret = SECRET
    ircd.ls_lines = 3
    client = started(make_config(ircd, sasl_secret=SECRET))
    wait_for(lambda: client.state == "registered")
    assert len(ircd.sent("CAP REQ")) == 1
    assert client.sasl_state == "authenticated"


def test_a_reserved_nick_without_a_secret_stops_instead_of_looping(ircd, started):
    ircd.sasl_secret = SECRET  # the nick has an account; this daemon has no secret
    client = started(make_config(ircd))
    wait_for(lambda: client.state == "sasl-refused")
    # The server closes with our CAP END unread, so the kernel may RESET the socket and
    # drop the 904 before it is read (that attempt reads as a failed connect and is
    # retried). The guarantee: once a 904 is read, no further attempt.
    seen = ircd.connections
    time.sleep(0.4)
    assert ircd.connections == seen


def test_the_secret_is_never_shown():
    config = MeshConfig(sasl_secret=SECRET)
    assert SECRET not in repr(config)
    client = MeshClient(config)
    assert SECRET not in repr(client)
    assert SECRET not in str(client.status())
    assert config == MeshConfig()  # never compared either


def test_take_agent_secret_removes_it_from_the_environment():
    env = {mc.ENV_AGENT_SECRET: f"  {SECRET}\n", "OTHER": "x"}
    assert mc.take_agent_secret(env) == SECRET
    assert env == {"OTHER": "x"}
    assert mc.take_agent_secret(env) == ""


def test_from_env_never_reads_the_secret():
    config = MeshConfig.from_env({mc.ENV_AGENT_SECRET: SECRET})
    assert config.sasl_secret == ""


@pytest.mark.parametrize("length", [1, 290, 300, 301, 600])
def test_payload_chunking_follows_the_400_rule(length):
    import base64

    lines = mc.sasl_plain_lines("spark-gwen", "s" * length)
    pieces = [line.split(" ", 1)[1] for line in lines]
    assert all(len(p) <= 400 for p in pieces)
    data = "".join(p for p in pieces if p != "+")
    assert base64.b64decode(data) == b"\0spark-gwen\0" + b"s" * length
    if len(data) % 400 == 0:
        assert pieces[-1] == "+"
    else:
        assert len(pieces[-1]) < 400


def test_once_records_stay_once_across_reconnects(ircd, started):
    client = started(make_config(ircd))
    for _ in range(3):
        wait_for(lambda: client.state == "registered")
        ircd.push(":spark 421 spark-gwen PRESENCE :Unknown command")
        ircd.push(":spark 501 spark-gwen :Unknown MODE flag")
        wait_for(lambda: any(d.code == "mesh-mode-refused" for d in client.degradations))
        before = ircd.connections
        ircd.drop_all()
        wait_for(lambda: ircd.connections > before)
    codes = [d.code for d in client.degradations]
    assert codes.count("mesh-presence-unsupported") == 1
    assert codes.count("mesh-mode-refused") == 1


def test_the_draining_line_is_counted(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.presence()["sent"] == 1)
    client.close(2.0)
    wait_for(lambda: ircd.sent("QUIT"))
    assert client.presence()["sent"] == 2
    assert client.presence()["state"] == "draining"
