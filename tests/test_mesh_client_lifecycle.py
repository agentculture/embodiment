"""Part of the ``test_mesh_client`` suite: lifecycle.

Split from ``tests/test_mesh_client.py``; helpers in ``tests/_mesh_client_support.py``.
"""

from __future__ import annotations

import ast
import asyncio
import re
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import mesh_client
from embodiment import mesh_client as mc
from embodiment.mesh_client import MeshClient, MeshCloseReport
from tests import _mesh_client_support as _support
from tests._mesh_client_support import (
    _presences,
    _pump_once,
    _Recorder,
    make_config,
    wait_for,
)

ircd = _support.ircd
started = _support.started


# ── drop + reconnect ────────────────────────────────────────────────────────


def test_dropped_connection_records_and_reconnects(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    ircd.drop_all()
    wait_for(lambda: any(d.code == "mesh-connection-dropped" for d in client.degradations))
    wait_for(lambda: ircd.connections == 2 and client.status()["state"] == "registered")
    assert client.status()["counts"]["reconnects"] == 1
    assert ircd.sent("NICK") == ["NICK spark-gwen", "NICK spark-gwen"]
    wait_for(lambda: ircd.lines.count("JOIN #general") == 2)


def test_connect_refused_backs_off_within_bound(ircd, started):
    port = ircd.port
    ircd.stop()
    config = make_config(ircd, port=port, backoff_initial=0.02, backoff_max=0.05)
    client = started(config)
    wait_for(lambda: client.status()["counts"]["connect_attempts"] >= 4)
    codes = [d.code for d in client.degradations]
    # one record per failure streak, not per attempt
    assert codes == ["mesh-connect-failed"]
    assert client.status()["state"] in ("backoff", "connecting")


def test_silent_server_trips_liveness_and_reconnects(ircd, started):
    ircd.answer_ping = False
    client = started(make_config(ircd, ping_interval=0.1, ping_timeout=0.1))
    wait_for(lambda: client.status()["state"] == "registered")
    wait_for(lambda: ircd.sent("PING"))
    wait_for(lambda: any(d.code == "mesh-connection-dropped" for d in client.degradations))
    wait_for(lambda: ircd.connections >= 2)


def test_register_timeout_records_and_retries(ircd, started):
    ircd.send_welcome = False
    client = started(make_config(ircd, register_deadline=0.1))
    wait_for(lambda: any(d.code == "mesh-register-timeout" for d in client.degradations))
    wait_for(lambda: ircd.connections >= 2)


# ── close ───────────────────────────────────────────────────────────────────


def test_close_sends_quit_and_reports_graceful(ircd):
    client = MeshClient(make_config(ircd))
    client.start()
    wait_for(lambda: client.status()["state"] == "registered")
    report = client.close(2.0)
    assert isinstance(report, MeshCloseReport)
    assert report.graceful
    assert client.status()["state"] == "closed"
    wait_for(lambda: ircd.sent("QUIT"))
    assert client.send("#general", "after close") is False


def test_close_never_raises_unstarted_twice_and_zero_deadline(ircd):
    client = MeshClient(make_config(ircd))
    assert client.close(0.0).graceful
    assert client.close(None).graceful
    started_client = MeshClient(make_config(ircd))
    started_client.start()
    started_client.close(0.0)
    started_client.close(1.0)


def test_close_while_backing_off_is_prompt(ircd):
    port = ircd.port
    ircd.stop()
    client = MeshClient(make_config(ircd, port=port, backoff_initial=30.0, backoff_max=30.0))
    client.start()
    wait_for(lambda: client.status()["state"] == "backoff")
    began = time.monotonic()
    report = client.close(2.0)
    assert time.monotonic() - began < 2.0
    assert report.graceful


def test_start_is_idempotent(ircd):
    client = MeshClient(make_config(ircd))
    client.start()
    client.start()
    wait_for(lambda: client.status()["state"] == "registered")
    time.sleep(0.1)
    assert ircd.connections == 1
    client.close(2.0)


# ── structure ───────────────────────────────────────────────────────────────


def test_stdlib_only_and_no_subprocess():
    # The client now lives in the facade and its sibling modules (the 400-line split).
    package = Path(mesh_client.__file__).parent
    names = ("mesh_client", "mesh_values", "mesh_wire", "mesh_presence", "mesh_client_state")
    names += ("mesh_client_api", "mesh_session", "mesh_sasl", "mesh_receive")
    imported: set[str] = set()
    for name in names:
        tree = ast.parse((package / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
    allowed = {
        "__future__",
        "asyncio",
        "base64",  # the SASL PLAIN payload (#121 part 2)
        "collections",
        "contextlib",  # PresenceGauge.busy (#121)
        "dataclasses",
        "datetime",  # PRESENCE "since" (#121)
        "json",  # the PRESENCE payload (#121)
        "os",
        "re",
        "threading",
        "time",
        "typing",
        "embodiment",
    }
    assert imported <= allowed, imported - allowed
    assert "subprocess" not in imported
    assert "culture" not in imported


def test_a_create_line_filled_to_the_budget_still_fits_the_server_bound(ircd, started):
    """Review of #117: chunks were sized for 'THREAD REPLY', one byte shorter than the
    'THREAD CREATE' head the first line gets, so it could reach 8193 bytes."""
    client = started(make_config(ircd))
    wait_for(lambda: client.status()["state"] == "registered")
    reply_head = "THREAD REPLY #general ask-1 :"
    text = "x" * (mc.MAX_LINE_BYTES - len(reply_head) - 2)  # fills the REPLY budget exactly
    assert client.create_thread("#general", "ask-1", text)
    wait_for(lambda: len(ircd.sent("THREAD")) >= 1)
    lines = ircd.sent("THREAD")
    assert lines[0].startswith("THREAD CREATE #general ask-1 :")
    assert all(len(line.encode()) + 2 <= mc.MAX_LINE_BYTES for line in lines)
    assert "".join(line.split(" :", 1)[1] for line in lines) == text


def test_a_line_whose_drain_fails_is_a_dropped_send_not_lost(ircd: Any) -> None:
    client = MeshClient(make_config(ircd))

    async def broken() -> None:
        raise ConnectionResetError("peer gone")

    _pump_once(client, broken)
    counts = client.status()["counts"]
    assert counts["sent"] == 0
    assert counts["dropped_sends"] == 1


def test_a_line_whose_drain_is_cancelled_is_a_dropped_send_not_lost(ircd: Any) -> None:
    client = MeshClient(make_config(ircd))

    async def forever() -> None:
        await asyncio.sleep(3600)

    _pump_once(client, forever, cancel=True)
    counts = client.status()["counts"]
    assert counts["sent"] == 0
    assert counts["dropped_sends"] == 1


def test_registration_sets_mode_a_and_publishes_idle(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: ircd.sent("PRESENCE "))
    assert ircd.sent("MODE ") == ["MODE spark-gwen +A"]
    first = _presences(ircd)[0]
    assert first["state"] == "idle"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", first["since"])
    assert client.status()["presence"]["state"] == "idle"


def test_mode_and_presence_come_before_join(ircd, started):
    started(make_config(ircd))
    wait_for(lambda: ircd.sent("JOIN "))
    commands = [line.split(" ", 1)[0] for line in ircd.lines]
    assert commands.index("MODE") < commands.index("JOIN")
    assert commands.index("PRESENCE") < commands.index("JOIN")


def test_a_state_change_is_published_once(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.state == "registered" and ircd.sent("PRESENCE "))
    assert client.set_presence("thinking") is True
    assert client.set_presence("thinking") is True  # no change: nothing sent
    wait_for(lambda: len(ircd.sent("PRESENCE ")) == 2)
    time.sleep(0.1)
    assert [p["state"] for p in _presences(ircd)] == ["idle", "thinking"]
    wait_for(lambda: client.status()["counts"]["presence_sent"] == 2)


def test_unknown_state_is_refused(ircd, started):
    client = started(make_config(ircd))
    assert client.set_presence("asleep") is False
    assert client.status()["presence"]["state"] == "idle"


def test_busy_state_heartbeats_with_its_own_since(ircd, started):
    client = started(make_config(ircd, presence_heartbeat=0.1))
    wait_for(lambda: client.state == "registered")
    client.set_presence("thinking")
    wait_for(lambda: len(ircd.sent("PRESENCE ")) >= 4)
    beats = [p for p in _presences(ircd) if p["state"] == "thinking"]
    assert len({p["since"] for p in beats}) == 1


def test_idle_is_not_heartbeated(ircd, started):
    client = started(make_config(ircd, presence_heartbeat=0.05))
    wait_for(lambda: client.state == "registered" and ircd.sent("PRESENCE "))
    time.sleep(0.3)
    assert len(ircd.sent("PRESENCE ")) == 1


def test_state_set_before_registration_is_the_first_published(ircd, started):
    client = MeshClient(make_config(ircd))
    client.set_presence("thinking")
    client.start()
    try:
        wait_for(lambda: ircd.sent("PRESENCE "))
        assert _presences(ircd)[0]["state"] == "thinking"
    finally:
        client.close(2.0)


def test_graceful_close_sends_draining_before_quit(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.state == "registered" and ircd.sent("PRESENCE "))
    client.close(2.0)
    wait_for(lambda: ircd.sent("QUIT"))
    lines = list(ircd.lines)
    drain = next(i for i, line in enumerate(lines) if '"draining"' in line)
    assert drain < lines.index(next(line for line in lines if line.startswith("QUIT")))


def test_a_server_without_presence_is_recorded_once(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.state == "registered")
    ircd.push(":spark 421 spark-gwen PRESENCE :Unknown command")
    ircd.push(":spark 421 spark-gwen PRESENCE :Unknown command")
    ircd.push(":spark 501 spark-gwen :Unknown MODE flag")
    wait_for(lambda: any(d.code == "mesh-mode-refused" for d in client.degradations))
    codes = [d.code for d in client.degradations]
    assert codes.count("mesh-presence-unsupported") == 1
    assert client.state == "registered"


def test_a_421_for_another_command_is_not_a_presence_record(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.state == "registered")
    ircd.push(":spark 421 spark-gwen FOO :Unknown command")
    ircd.push(":spark 501 spark-gwen :Unknown MODE flag")
    wait_for(lambda: any(d.code == "mesh-mode-refused" for d in client.degradations))
    assert all(d.code != "mesh-presence-unsupported" for d in client.degradations)


def test_gauge_reports_edges_only_across_overlapping_calls():
    gauge = mc.PresenceGauge()
    rec = _Recorder()
    gauge.attach(rec)
    with gauge.busy():
        with gauge.busy():
            assert gauge.inflight == 2
        assert gauge.inflight == 1
    assert gauge.inflight == 0
    assert rec.states == ["idle", "thinking", "idle"]


def test_gauge_tells_a_late_client_the_current_state():
    gauge = mc.PresenceGauge()
    rec = _Recorder()
    with gauge.busy():
        gauge.attach(rec)
    assert rec.states == ["thinking", "idle"]


def test_gauge_without_a_client_is_a_no_op():
    gauge = mc.PresenceGauge()
    with gauge.busy():
        pass
    assert gauge.inflight == 0


def test_gauge_counts_a_raising_client_and_never_raises():
    gauge = mc.PresenceGauge()
    rec = _Recorder()
    gauge.attach(rec)
    rec.fail = True
    with gauge.busy():
        pass
    assert gauge.failures == 2
    assert gauge.inflight == 0


def test_gauge_releases_on_an_exception_inside():
    gauge = mc.PresenceGauge()
    rec = _Recorder()
    gauge.attach(rec)

    def failing_completion() -> None:
        with gauge.busy():
            raise ValueError("completion failed")

    with pytest.raises(ValueError):
        failing_completion()
    assert rec.states[-1] == "idle"
    assert gauge.inflight == 0


def test_presence_reader_counts_lines_sent(ircd, started):
    client = started(make_config(ircd))
    wait_for(lambda: client.presence()["sent"] == 1)
    assert client.presence()["state"] == "idle"


def test_queued_presence_lines_are_not_dropped_sends():
    queue: asyncio.Queue[str] = asyncio.Queue()
    for line in ("PRESENCE :{}", "PRIVMSG #general :hi", "THREAD CREATE #g t :x", "PRESENCE :{}"):
        queue.put_nowait(line)
    assert mc._unsent_messages(queue) == 2
    assert queue.empty()


def test_after_a_421_the_connection_publishes_no_more_presence(ircd, started):
    client = started(make_config(ircd, presence_heartbeat=0.05))
    wait_for(lambda: client.state == "registered" and ircd.sent("PRESENCE "))
    ircd.push(":spark 421 spark-gwen PRESENCE :Unknown command")
    wait_for(lambda: any(d.code == "mesh-presence-unsupported" for d in client.degradations))
    before = len(ircd.sent("PRESENCE "))
    client.set_presence("thinking")
    time.sleep(0.3)
    assert len(ircd.sent("PRESENCE ")) == before
    client.close(2.0)
    wait_for(lambda: ircd.sent("QUIT"))
    assert len(ircd.sent("PRESENCE ")) == before  # no draining either
