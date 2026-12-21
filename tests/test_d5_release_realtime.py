"""The realtime path D5 leaves alone, pinned by the hashes of its source."""

from __future__ import annotations

import ast
import hashlib

import pytest

from embodiment.explain.catalog import ENTRIES
from tests._d5_release_support import (
    _BARGE_IN,
    _EARS_THREAD,
    _HELPERS,
    _LOOP_CALL,
    _MESH_CLIENT,
    _ON_EVENT,
    _PIN_HELP,
    _ROOT,
    _digest,
    _function_source,
    _method_source,
)


class TestTheRealtimePathIsLeftAlone:
    """The ears thread, barge-in, the loop call, the mesh client and the helpers they call
    are pinned by hash to their source at 0.26.0.

    What this does not pin: D5 added a new caller to the shared playback path. The arrival
    tone (``ArrivalVoice`` through ``DaemonApp._arrival_play``, on the arrival voice worker's
    thread) calls ``endpoint.play`` -- ``HostEndpoint.play`` on the rig -- which until D5 only
    the voice's sentences called. ``HostEndpoint.stop_playback``, which barge-in calls, is
    pinned below and is unchanged; the new caller is not. Because of that caller,
    ``HostEndpoint.play`` now opens its player under a lock of its own (two threads could each
    open one; ``tests/test_audio_host_play_race.py``), which ``stop_playback`` never takes.
    """

    @pytest.mark.parametrize(
        ("path", "name", "digest"),
        [
            ("embodiment/daemon/app_dx_threads.py", "_ears_main", _EARS_THREAD),
            ("embodiment/daemon/app_dx_threads.py", "_on_event", _ON_EVENT),
            ("embodiment/daemon/app_dx_barge.py", "_barge_in", _BARGE_IN),
        ],
    )
    def test_the_ears_thread_and_barge_in_source(self, path: str, name: str, digest: str) -> None:
        source = _function_source(path, name)
        assert _digest(source) == digest, _PIN_HELP

    @pytest.mark.parametrize(("path", "cls", "name", "digest"), _HELPERS)
    def test_the_helpers_those_paths_call(
        self, path: str, cls: str, name: str, digest: str
    ) -> None:
        assert _digest(_method_source(path, cls, name)) == digest, _PIN_HELP

    def test_the_loop_call_in_turn_py(self) -> None:
        code = (_ROOT / "embodiment/turn.py").read_text(encoding="utf-8")
        calls = [
            ast.get_source_segment(code, n)
            for n in ast.walk(ast.parse(code))
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "loop_run"
        ]
        assert len(calls) == 1
        assert _digest(calls[0] or "") == _LOOP_CALL, _PIN_HELP

    def test_the_mesh_client_file(self) -> None:
        # The client is the facade plus its sibling modules (the 400-line split); the pin
        # covers all of them, in this order.
        names = ("mesh_client", "mesh_values", "mesh_wire", "mesh_presence", "mesh_client_state")
        names += ("mesh_client_api", "mesh_session", "mesh_sasl", "mesh_receive")
        raw = b"".join(
            (_ROOT / f"embodiment/{name}.py").read_bytes().replace(b"\r\n", b"\n") for name in names
        )
        assert hashlib.sha256(raw).hexdigest() == _MESH_CLIENT, _PIN_HELP

    @pytest.mark.parametrize("doc", ["CLAUDE.md", "README.md", "docs/rollout-d5.md", "explain"])
    def test_the_bound_for_arrival_words_is_said_not_verified(self, doc: str) -> None:
        """No test measures real audio stopping (review finding 8): every document that
        speaks of it says the 0.2 seconds are NOT VERIFIED until measured on the rig."""
        text = ENTRIES[()] if doc == "explain" else (_ROOT / doc).read_text(encoding="utf-8")
        flat = " ".join(text.split())
        assert "0.2 seconds" in flat
        assert "NOT VERIFIED until measured with a real speaker and microphone on the rig" in flat

    def test_the_barge_in_bound(self) -> None:
        from embodiment.voice import BARGE_IN_BOUND_S

        assert BARGE_IN_BOUND_S == 0.2
