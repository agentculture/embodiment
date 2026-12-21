"""The audio host: the capture loop, the cooldown and the import allow-list scan."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from embodiment.audio.host import (
    _OPEN_COOLDOWN_BASE_S,
    DEGRADED_DEVICE_MISMATCH,
    DEGRADED_OPEN,
    HostEndpoint,
    _pw_find_stream_node,
)
from tests._audio_host_support import (
    PLAYBACK_BINARIES,
    REPO_ROOT,
    _fake_which,
    _make_popen,
    _silence_frame,
    _wait_until,
)
from tests._audio_host_support_clients import ClientPidState, _client_obj, _stream_node_obj
from tests._package_sources import package_files

# ---------------------------------------------------------------------------
# seams pinned before the S3776 refactor (PR #87): branches the helpers
# extracted from _capture_loop / play / _pw_find_stream_node /
# _verify_pipewire_link must keep byte-for-byte — same counters, same
# codes, same events.
# ---------------------------------------------------------------------------


def test_capture_loop_callback_raise_is_counted_and_capture_continues():
    """A raising frame callback is ONE callback_errors tick per frame, never
    the end of capture and never a degradation_in."""
    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=_make_popen())
    seen: list[int] = []

    def boom(frame: bytes) -> None:
        seen.append(len(frame))
        raise RuntimeError("consumer fault")

    endpoint.start_capture(boom)
    _wait_until(lambda: len(seen) >= 3)
    status = endpoint.status()
    assert status["callback_errors"] >= 3
    assert status["degradation_in"] is None
    assert endpoint._capturing is True  # noqa: SLF001 - the loop kept going
    endpoint.close(2.0)


def test_capture_loop_numpy_import_failure_is_counted_and_delivers_nothing():
    """A numpy that cannot be imported is a per-frame callback_errors tick,
    zero frames delivered, and NO degradation_in (mute-drop and EOF are the
    only other exits from that loop)."""

    def no_numpy():
        raise ImportError("numpy unavailable")

    endpoint = HostEndpoint(
        which=_fake_which({"arecord", "aplay"}), popen=_make_popen(), numpy_importer=no_numpy
    )
    received: list[bytes] = []
    endpoint.start_capture(received.append)
    _wait_until(lambda: endpoint.status()["callback_errors"] >= 2)
    status = endpoint.status()
    assert status["callback_errors"] >= 2
    assert received == []
    assert status["degradation_in"] is None
    endpoint.close(2.0)


def test_play_after_an_expired_cooldown_records_recovered_and_clears_the_degradation():
    """The out-direction recovery branch of play(): a first spawn that fails
    (DEGRADED_OPEN, cooldown armed), then — once the cooldown has expired —
    a successful spawn clears degradation_out, resets the backoff and records
    exactly one ``recovered``/``out`` event."""
    calls = {"n": 0}
    inner = _make_popen()

    def popen(argv, **kwargs):
        if argv[0] in PLAYBACK_BINARIES:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("fake: first player spawn fails")
        return inner(argv, **kwargs)

    endpoint = HostEndpoint(which=_fake_which({"arecord", "aplay"}), popen=popen)
    endpoint.play(_silence_frame(480))
    assert endpoint.status()["degradation_out"]["code"] == DEGRADED_OPEN
    assert endpoint.status()["playback_dropped_no_device"] == 1
    assert endpoint._out_open_backoff_s > _OPEN_COOLDOWN_BASE_S  # noqa: SLF001 - doubled

    endpoint.play(_silence_frame(480))  # inside the cooldown: dropped, not retried
    assert calls["n"] == 1
    assert endpoint.status()["playback_dropped_no_device"] == 2

    endpoint._out_open_cooldown_until = 0.0  # noqa: SLF001 - expire the cooldown
    endpoint.play(_silence_frame(480))
    assert calls["n"] == 2
    status = endpoint.status()
    assert status["degradation_out"] is None
    assert endpoint._out_open_backoff_s == _OPEN_COOLDOWN_BASE_S  # noqa: SLF001 - reset
    recovered = [e for e in endpoint.events if e.get("type") == "recovered"]
    assert recovered == [{"type": "recovered", "direction": "out"}]
    endpoint.close(2.0)


def test_pw_find_stream_node_unparsable_node_pid_falls_through_to_the_client_pid():
    """Resolution order pin: a node whose own ``application.process.id`` is
    garbage is NOT a resolved-to-another-pid exclusion — it falls through to
    the ``client.id`` hop and matches ours there."""
    our_pid = 4242
    node = _stream_node_obj(301, client_id=300)
    node["info"]["props"]["application.process.id"] = "not-a-pid"
    dump = [_client_obj(300, our_pid), node]
    found, ambiguous = _pw_find_stream_node(dump, "Stream/Output/Audio", pid=our_pid)
    assert found is not None
    assert found["id"] == 301
    assert ambiguous is False


class _AmbiguousCaptureState(ClientPidState):
    """Two pw-record streams with no pid anywhere: ours and a foreign one."""

    def dump_json(self) -> bytes | None:
        payload = super().dump_json()
        if payload is None:
            return None
        objs = json.loads(payload)
        objs.append(_stream_node_obj(9001, name="pw-record", media_class="Stream/Input/Audio"))
        return json.dumps(objs).encode("utf-8")


def test_verify_pipewire_link_capture_direction_ambiguity_ticks_the_capture_counter():
    """The direction-tagged counter in _verify_pipewire_link: an ambiguous
    CAPTURE verification ticks capture_target_ambiguous_count, never the
    playback one, and ends in an honest mismatch."""
    state = _AmbiguousCaptureState(foreign="no_pid")
    endpoint = HostEndpoint(
        which=_fake_which({"pw-record", "pw-play", "arecord", "aplay"}),
        popen=_make_popen(pw_state=state),
    )
    endpoint.start_capture(lambda _f: None)
    _wait_until(lambda: endpoint.status()["capture_target_verified"] is not None)
    status = endpoint.status()
    assert status["capture_target_verified"] is False
    assert status["capture_target_ambiguous_count"] == 1
    assert status["playback_target_ambiguous_count"] == 0
    assert status["degradation_in"]["code"] == DEGRADED_DEVICE_MISMATCH
    endpoint.close(2.0)


# ---------------------------------------------------------------------------
# criterion 3 — the import graph: turn/daemon import the protocol only
# ---------------------------------------------------------------------------

#: The only module UNCONDITIONALLY allowed to import embodiment.audio.host:
#: the module itself. `embodiment.daemon.app` gets a NARROWER exception —
#: see `_find_host_import_violations_outside_main` — never a blanket
#: allow-list entry for the whole file.
_ALLOWED_HOST_IMPORTERS = {"embodiment.audio.host"}


#: The daemon's composition root, and the ONLY function in it allowed to
#: import a concrete AudioEndpoint (round 7b finding 3). t15's `main()`
#: wires `HostEndpoint` there; `DaemonApp` itself is built against the
#: `AudioEndpoint` protocol only. Named explicitly rather than "app.py may
#: import host.py anywhere in the file", which would also have passed if
#: `DaemonApp` imported it at module scope.
#: `main()` moved to `embodiment.daemon.app.entry` in the 400-line split (the facade
#: `embodiment.daemon.app` re-exports it); the exception follows the function.
_DAEMON_APP_MODULE = "embodiment.daemon.app.entry"


_DAEMON_APP_ALLOWED_FUNCTION = "main"


def _module_name_for(py_file: Path, package_root: Path) -> str:
    parts = py_file.relative_to(package_root.parent).parts
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts = parts[:-1] + (parts[-1][:-3],)
    return ".".join(parts)


def _is_host_import_node(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return any(
            a.name == "embodiment.audio.host" or a.name.startswith("embodiment.audio.host.")
            for a in node.names
        )
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        if module == "embodiment.audio.host":
            return True
        if module == "embodiment.audio" and any(a.name == "host" for a in node.names):
            return True
    return False


def _imports_audio_host(tree: ast.AST) -> bool:
    return any(_is_host_import_node(node) for node in ast.walk(tree))


def _find_host_import_violations_outside_main(tree: ast.AST) -> list[str]:
    """Every `embodiment.audio.host` import whose NEAREST enclosing
    FunctionDef/AsyncFunctionDef is not literally named "main" (module
    scope, a class body, or any other function/nested function all count as
    outside). Returns a line-numbered description per violation, or `[]`.
    """
    violations: list[str] = []

    def walk(node: ast.AST, enclosing_function: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            child_enclosing = enclosing_function
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                child_enclosing = child.name
            if _is_host_import_node(child) and enclosing_function != _DAEMON_APP_ALLOWED_FUNCTION:
                where = enclosing_function or "module scope"
                violations.append(f"line {getattr(child, 'lineno', '?')} (in {where})")
            walk(child, child_enclosing)

    walk(tree, None)
    return violations


def test_criterion3_no_module_outside_audio_imports_host_except_the_named_allowlist():
    """embodiment.daemon.app is the daemon's composition root — the one
    place SUPPOSED to wire a concrete AudioEndpoint in — but ONLY inside
    `main()` (round 7b finding 3): t15's `main()` constructs `HostEndpoint`
    there, while `DaemonApp` itself depends on the `AudioEndpoint` protocol
    only. A module-scope (or any other function's) host import in app.py
    still fails this test, unlike a blanket per-file allow-list entry."""
    package_root = REPO_ROOT / "embodiment"
    offenders = []
    for py_file in sorted(package_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        module_name = _module_name_for(py_file, package_root)
        if module_name in _ALLOWED_HOST_IMPORTERS:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        if module_name == _DAEMON_APP_MODULE:
            if _find_host_import_violations_outside_main(tree):
                offenders.append(module_name)
            continue
        if _imports_audio_host(tree):
            offenders.append(module_name)

    assert offenders == [], (
        f"{offenders} import embodiment.audio.host directly; only "
        f"{sorted(_ALLOWED_HOST_IMPORTERS)} unconditionally, and "
        f"{_DAEMON_APP_MODULE} inside {_DAEMON_APP_ALLOWED_FUNCTION}() only, may — "
        "everything else must depend on embodiment.audio.endpoint.AudioEndpoint only."
    )


def test_criterion3_daemon_app_host_import_allowed_only_inside_main():
    """Round 7b finding 3, proven with planted fixtures since daemon/app.py
    does not exist in this worktree (t15's own branch)."""
    inside_main = (
        "def main():\n    from embodiment.audio.host import HostEndpoint\n    return HostEndpoint\n"
    )
    assert _find_host_import_violations_outside_main(ast.parse(inside_main)) == []

    module_scope = "from embodiment.audio.host import HostEndpoint\n\ndef main():\n    pass\n"
    assert _find_host_import_violations_outside_main(ast.parse(module_scope))

    other_function = (
        "def setup():\n"
        "    from embodiment.audio.host import HostEndpoint\n"
        "    return HostEndpoint\n"
        "\n"
        "def main():\n"
        "    pass\n"
    )
    assert _find_host_import_violations_outside_main(ast.parse(other_function))

    nested_inside_main_but_not_named_main = (
        "def main():\n"
        "    def _load():\n"
        "        from embodiment.audio.host import HostEndpoint\n"
        "        return HostEndpoint\n"
        "    return _load()\n"
    )
    assert _find_host_import_violations_outside_main(
        ast.parse(nested_inside_main_but_not_named_main)
    )


def test_criterion3_turn_and_daemon_modules_specifically_stay_clean():
    targets = [*package_files("turn"), *package_files("memory")]
    daemon_dir = REPO_ROOT / "embodiment" / "daemon"
    composition_root = daemon_dir / "app" / "entry.py"  # main(), checked by the scan above
    if daemon_dir.is_dir():
        targets.extend(p for p in daemon_dir.rglob("*.py") if p != composition_root)

    for target in targets:
        if not target.is_file():
            continue
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        assert not _imports_audio_host(tree), f"{target} imports embodiment.audio.host"


def test_criterion3_scanner_actually_detects_a_planted_violation(tmp_path):
    planted = tmp_path / "planted_violation.py"
    planted.write_text("from embodiment.audio.host import HostEndpoint\n")
    tree = ast.parse(planted.read_text(), filename=str(planted))
    assert _imports_audio_host(tree)

    clean = tmp_path / "clean.py"
    clean.write_text("from embodiment.audio.endpoint import AudioEndpoint\n")
    tree3 = ast.parse(clean.read_text(), filename=str(clean))
    assert not _imports_audio_host(tree3)
