"""The audio host: PipeWire resolution, the link verification and the transient dumps."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - test-only, fixed argv, real small Python children

from embodiment.audio.host import DEGRADED_DEVICE_MISMATCH, HostEndpoint, _pw_find_stream_node
from tests._audio_host_support import (
    FakePwDumpState,
    _fake_which,
    _make_popen,
    _pw_device_nodes,
    _silence_frame,
    _wait_until,
)
from tests._audio_host_support_clients import ClientPidState, _client_obj, _stream_node_obj


def test_round9_client_id_resolves_the_pid_when_the_node_omits_it():
    """A node with NO application.process.id of its own is still identified
    correctly via its client.id -> the Client object's pipewire.sec.pid."""
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=ClientPidState()),
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    status = endpoint.status()
    assert status["playback_target_verified"] is True
    assert status["playback_target_ambiguous_count"] == 0
    endpoint.close(2.0)


def test_round9_two_pwplay_streams_only_the_client_pid_path_picks_ours():
    """A SECOND, unrelated pw-play stream (its own resolvable-but-wrong
    client pid) sits ahead of ours in the dump. If the old name-match
    fallback were still in play it would return the FIRST pw-play node
    (the foreign one) and could confirm the wrong stream; the client-pid
    path must pick OURS regardless of order."""
    state = ClientPidState(foreign="resolvable")
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    status = endpoint.status()
    assert status["playback_target_verified"] is True
    assert status["playback_target_ambiguous_count"] == 0
    endpoint.close(2.0)


def test_round9_two_pwplay_streams_with_no_pid_anywhere_is_ambiguous_never_verified():
    """Two pw-play streams, NEITHER carrying a resolvable pid anywhere (not
    on the node, not on a Client object) -> the name match yields two
    candidates, which must be reported ambiguous and NEVER verified=True.
    Only OUR tracked subprocess is killed as a mismatch; the unrelated
    foreign stream (which this module never even names) is never touched."""
    state = ClientPidState(foreign="no_pid")
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    status = endpoint.status()
    assert status["playback_target_verified"] is False
    assert status["playback_target_ambiguous_count"] == 1
    assert status["degradation_out"]["code"] == DEGRADED_DEVICE_MISMATCH
    assert status["playing"] is False  # our own stream killed, never left sounding
    endpoint.close(2.0)


# ---------------------------------------------------------------------------
# round 9 finding 3: a wedged pw-dump must not stall verification past its
# own budget — each pw-dump call inside _verify_pipewire_link is bounded by
# whatever remains of the 300 ms verify window, not the full 5 s default.
# ---------------------------------------------------------------------------


def test_round9_verify_pw_dump_calls_are_bounded_by_the_remaining_verify_budget():
    """A `pw-dump` that would itself take longer than what remains of the
    verify budget must not be allowed to run that long — each call inside
    `_verify_pipewire_link` is capped at the REMAINING budget, not the full
    5 s `_PW_DUMP_TIMEOUT_S` default."""
    from embodiment.audio.host import _PW_DUMP_TIMEOUT_S

    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}), popen=_make_popen()
    )
    seen_timeouts: list[float] = []
    real_run_pw_dump = endpoint._run_pw_dump  # noqa: SLF001 - test-only introspection

    def spy(timeout=_PW_DUMP_TIMEOUT_S):
        seen_timeouts.append(timeout)
        return real_run_pw_dump(timeout=timeout)

    endpoint._run_pw_dump = spy  # noqa: SLF001 - test-only monkeypatch
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    assert seen_timeouts, "expected _verify_pipewire_link to call _run_pw_dump at least once"
    assert all(t <= 0.3 + 1e-9 for t in seen_timeouts), seen_timeouts
    endpoint.close(2.0)


# ---------------------------------------------------------------------------
# round 9 finding 2: a wpctl timeout whose post-kill cleanup ALSO raises must
# still count as exactly ONE fault on playback_volume_unparsable_count.
# ---------------------------------------------------------------------------


class _TimeoutTwiceProc:
    """A fake Popen whose `communicate()` raises TimeoutExpired every call —
    the FIRST time (the real wpctl call) and again on the post-kill cleanup
    `communicate()` — the exact double-failure shape round 9 finding 2 is
    about: ONE genuine fault (the timeout), whose cleanup ALSO raises."""

    def __init__(self, argv):
        self._argv = argv
        self.returncode: int | None = None

    def communicate(self, timeout=None):
        raise subprocess.TimeoutExpired(cmd=self._argv, timeout=timeout or 0)

    def kill(self):
        pass


def test_round9_wpctl_timeout_increments_unparsable_count_exactly_once():
    def popen(argv, **kwargs):
        if argv[0] == "wpctl":
            return _TimeoutTwiceProc(argv)
        return _make_popen()(argv, **kwargs)

    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}), popen=popen
    )
    status = endpoint.status()
    assert status["playback_volume"] is None
    assert status["playback_volume_unparsable_count"] == 1
    assert status["callback_errors"] == 1  # the cleanup-after-kill's own raise, recorded once
    endpoint.close(2.0)


def test_round10_foreign_only_dump_is_not_found_never_the_foreign_node():
    """Our node has not appeared yet; a foreign pw-play's Client pid HAS —
    the dump reports a resolvable Client pid at all, so a name match must
    not fire and the foreign node must never be returned as ours."""
    foreign_client_id, foreign_node_id = 100, 101
    dump = [
        _client_obj(foreign_client_id, 999999),
        _stream_node_obj(foreign_node_id, client_id=foreign_client_id),
    ]
    node, ambiguous = _pw_find_stream_node(dump, "Stream/Output/Audio", pid=12345)
    assert node is None
    assert ambiguous is False


def test_round10_our_node_appears_one_poll_later_and_is_picked():
    """The very next dump — same foreign stream, now alongside ours — must
    resolve to OUR node, never the foreign one, regardless of list order."""
    our_pid = 12345
    foreign_client_id, foreign_node_id = 100, 101
    our_client_id, our_node_id = 200, 201
    dump = [
        _client_obj(foreign_client_id, 999999),
        _stream_node_obj(foreign_node_id, client_id=foreign_client_id),
        _client_obj(our_client_id, our_pid),
        _stream_node_obj(our_node_id, client_id=our_client_id),
    ]
    node, ambiguous = _pw_find_stream_node(dump, "Stream/Output/Audio", pid=our_pid)
    assert node is not None
    assert node["id"] == our_node_id
    assert ambiguous is False


class TransientForeignThenOursState(FakePwDumpState):
    """The FIRST `pw-dump` call reports only a foreign pw-play (its own
    resolvable, unrelated Client pid) with no sign of our own stream yet;
    every later call also includes ours, correctly linked to the resolved
    sink — reproducing the exact race the coordinator's live probe hit."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._calls = 0
        self._foreign_client_id = 9001
        self._foreign_node_id = 9002

    def dump_json(self) -> bytes | None:
        if not self.resolvable:
            return None
        self._calls += 1
        objs = list(_pw_device_nodes())
        objs.append(_client_obj(self._foreign_client_id, 999999))
        objs.append(_stream_node_obj(self._foreign_node_id, client_id=self._foreign_client_id))
        if self._calls == 1:
            return json.dumps(objs).encode("utf-8")

        next_id = self._next_id
        for stream in self._streams:
            stream_id = next_id
            next_id += 1
            client_id = next_id
            next_id += 1
            objs.append(_client_obj(client_id, stream["pid"]))
            objs.append(
                _stream_node_obj(stream_id, client_id=client_id, media_class=stream["media_class"])
            )
            if stream["linked_to"] is not None:
                link_id = next_id
                next_id += 1
                if stream["media_class"] == "Stream/Output/Audio":
                    out_id, in_id = stream_id, stream["linked_to"]
                else:
                    out_id, in_id = stream["linked_to"], stream_id
                objs.append(
                    {
                        "id": link_id,
                        "type": "PipeWire:Interface:Link",
                        "info": {"output-node-id": out_id, "input-node-id": in_id},
                    }
                )
        self._next_id = next_id
        return json.dumps(objs).encode("utf-8")


def test_round10_verify_pipewire_link_survives_a_transient_foreign_only_dump():
    """_verify_pipewire_link polls PAST the first dump (foreign stream only,
    ours not yet visible) and settles True once ours appears — never
    treating the foreign stream as ours, never killing our own player over
    a stream that was never ours."""
    state = TransientForeignThenOursState()
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    endpoint.play(_silence_frame(480))
    _wait_until(lambda: endpoint.status()["playback_target_verified"] is not None)
    status = endpoint.status()
    assert status["playback_target_verified"] is True
    assert status["degradation_out"] is None
    assert status["playback_target_ambiguous_count"] == 0
    assert status["playback_target_mismatch_count"] == 0
    endpoint.close(2.0)


def test_round10_old_behaviour_would_have_failed_a_and_c():
    """Documents the regression this round fixes: round 9's own algorithm
    (name match built from ALL pw-play/pw-record nodes, unfiltered by
    whether their pid resolved to someone else) DOES return the foreign
    node as a match on a foreign-only dump — the exact live failure mode.
    Reverting the round 10 filter locally reproduces (a)'s and (c)'s
    failure; this test pins what that reverted algorithm returns, so the
    fix above must differ from it."""
    foreign_client_id, foreign_node_id = 100, 101
    dump = [
        _client_obj(foreign_client_id, 999999),
        _stream_node_obj(foreign_node_id, client_id=foreign_client_id),
    ]

    def old_algorithm(dump, media_class, pid):
        candidates = [
            {"id": o["id"], "props": o["info"]["props"]}
            for o in dump
            if o.get("type") == "PipeWire:Interface:Node"
            and o["info"]["props"].get("media.class") == media_class
        ]
        client_pids = {}
        for o in dump:
            if o.get("type") != "PipeWire:Interface:Client":
                continue
            props = o["info"]["props"]
            raw = props.get("pipewire.sec.pid", props.get("application.process.id"))
            if raw is not None:
                client_pids[o["id"]] = int(raw)
        for node in candidates:
            client_pid = client_pids.get(node["props"].get("client.id"))
            if client_pid is not None and client_pid == pid:
                return node, False
        name_matches = [
            node
            for node in candidates
            if str(node["props"].get("application.name") or "") in ("pw-play", "pw-record")
        ]
        if len(name_matches) == 1:
            return name_matches[0], False
        if len(name_matches) > 1:
            return None, True
        return None, False

    old_node, old_ambiguous = old_algorithm(dump, "Stream/Output/Audio", pid=12345)
    assert old_node is not None  # the bug, pinned
    assert old_node["id"] == foreign_node_id  # the bug, pinned
    assert old_ambiguous is False

    fixed_node, fixed_ambiguous = _pw_find_stream_node(dump, "Stream/Output/Audio", pid=12345)
    assert fixed_node is None  # round 10: never the foreign node
    assert fixed_ambiguous is False
