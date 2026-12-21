"""Shared fakes, helpers and fixtures of the ``test_d5_release`` test parts."""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path
from typing import Any, Iterator

from embodiment.arrivals import inlet as inlet_module
from embodiment.daemon import context_strip as cs
from embodiment.runs import claims as run_claims
from tests import test_daemon_arrival_turns as base
from tests.test_daemon_app import harness as _harness

harness = _harness


_ROOT = Path(__file__).resolve().parent.parent


_ROLLOUT = _ROOT / "docs" / "rollout-d5.md"


# ── criterion 1: every code D5 adds is declared ───────────────────────────────────────

#: The modules D5 added, whose module-level code constants are all D5's.
_D5_MODULES = (
    "embodiment/runs/book.py",
    "embodiment/runs/config.py",
    "embodiment/runs/control",
    "embodiment/runs/follow.py",
    "embodiment/runs/gate.py",
    "embodiment/runs/lane",
    "embodiment/runs/tool.py",
    "embodiment/push/service.py",
    "embodiment/push/subscriptions.py",
    "embodiment/arrivals/inlet",
    "embodiment/daemon/arrival_turns",
    "embodiment/daemon/arrival_voice",
    "embodiment/daemon/context_strip.py",
    "embodiment/daemon/push_relay.py",
    "embodiment/decider.py",
    "embodiment/http/run_routes.py",
    "embodiment/http/push_routes.py",
)


_CODE = re.compile(r"^[a-z]+(-[a-z0-9]+)+$")


#: Names the modules share with older code: not D5's to declare.
_NOT_D5_CODES = {"http-bad-request", "http-unknown-route", "http-method-not-allowed"}


def _files(path: str) -> list[Path]:
    """A module's source files: the file itself, or every ``.py`` file of a package."""
    target = _ROOT / path
    return sorted(target.rglob("*.py")) if target.is_dir() else [target]


def _constants(path: str) -> Iterator[tuple[str, str]]:
    for file in _files(path):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and _CODE.match(node.value.value)
                and isinstance(node.targets[0], ast.Name)
            ):
                yield node.targets[0].id, node.value.value


def _d5_codes() -> set[str]:
    return {v for path in _D5_MODULES for _, v in _constants(path)} - _NOT_D5_CODES


#: Codes the task reports named, each of which must be a constant in its module.
_NAMED = {
    "app-arrival-tone-failed": "embodiment/daemon/arrival_voice",
    "app-arrival-audio-fault": "embodiment/daemon/arrival_voice",
    "context-strip-embed-failed": "embodiment/daemon/context_strip.py",
    "context-strip-no-embedder": "embodiment/daemon/context_strip.py",
    "context-strip-refresh-failed": "embodiment/daemon/context_strip.py",
    "push-send-failed": "embodiment/daemon/push_relay.py",
    "push-queue-full": "embodiment/daemon/push_relay.py",
    "push-worker-failed": "embodiment/daemon/push_relay.py",
    "push-not-configured": "embodiment/http/push_routes.py",
    "push-no-key": "embodiment/daemon/push_relay.py",
    "push-refused-bad-endpoint": "embodiment/push/subscriptions.py",
    "push-refused-bad-keys": "embodiment/push/subscriptions.py",
    "push-refused-too-many": "embodiment/push/subscriptions.py",
    "push-refused-save-failed": "embodiment/push/subscriptions.py",
    "inlet-reserved-source": "embodiment/arrivals/inlet",
    "run-refused-read-timeout": "embodiment/runs/control",
}


def _records(func: ast.expr) -> bool:
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return bool(re.search(r"record|degrad", name))


# ── criterion 2: the realtime path is not changed by D5 ───────────────────────────────

#: Hashes of the source as it was at 0.26.0 (the commit D5 started from).
_EARS_THREAD = "46124a509a12c06a9d3cde5d3633f7a21b1ac45715849d3aabe7e1607b9979d2"


#: Changed in 0.29.1 for the barge-in decider (owner decision, 2026-12-21): with
#: ``EMBODIMENT_BARGE_DECIDER`` on, the handler calls ``_heard_onset``, ``_heard_stop`` and
#: ``_heard_transcript`` (``dx/barge_hold.py``), which take the decider's path. Off (the
#: default) they call exactly what the handler called before (``_barge_in``,
#: ``submit_transcript``). The calls moved into helpers to keep the handler's complexity low.
_ON_EVENT = "39bc3d21e77f12fbe7970dad39e85197b4a18d3ef8ced7dfba132df3631cd83e"


_BARGE_IN = "5ec66312f04629ef8eec906c6d43505514d9137dc8a53c523ca1be414e58cda6"


_LOOP_CALL = "bb20fb4d8837f981046ef105d1c2d172003ec7cdf3e130ede1e947e8fae62a6f"


#: Every file of the ``embodiment/mesh_client/`` package, in sorted path order. Recomputed when
#: the split modules became that package: only module names, docstring first lines and import
#: lines changed, no code.
_MESH_CLIENT = "4ad2ac9618952347589e00939b47e6802725e69db3d7ccb28f0655ea9a2f0a55"


#: The helpers those paths call, each checked unchanged against 0.26.0 (commit 2148b80)
#: when this pin was added: the same source then and now, so this is that source's hash.
_HELPERS = (
    (
        "embodiment/daemon/app",
        "_BargeMixin",
        "_supersede_turn_in_flight",
        "86b9eafe5a29e5c167ca46c95e440e8fc09e409248244bd8449dc814d7bf171d",
    ),
    (
        "embodiment/daemon/app",
        "_TurnMixin",
        "submit_transcript",
        # Changed in 0.29.1 (barge-in decider, review of PR 141 N3): a ``kept`` that carries
        # ``eos`` (a tracked segment's own end of speech) uses it and leaves ``_pending_eos``
        # alone; every other caller passes no ``eos`` and takes ``_pending_eos`` as before.
        "a1d74f11c44af0f7da04f9c6cb8188c58e6a305fb84646c3a198ce7b34bb9fe1",
    ),
    (
        "embodiment/daemon/app",
        "_LifecycleMixin",
        "_bounded",
        "18121ca1b1ee58c91032ef0f6d2f8f03ace0e1d42721049dd667353a2326dd37",
    ),
    (
        "embodiment/voice",
        "Voice",
        "on_speech_started",
        "f281deeb99054fb4aa472fa8c574c9f5af4a1f630d19e0e6c17c510c371304db",
    ),
    (
        "embodiment/audio/host",
        "HostEndpoint",
        "stop_playback",
        "4ecc1705a217e55e7591316895c5d67a3852bd036d7d8a78c59f525e5da30673",
    ),
)


_PIN_HELP = (
    "D5 must not change this (claims c21 and c25). If a later change must, change the pin "
    "in the same commit and say why."
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _method_source(path: str, cls: str, name: str) -> str:
    found: list[str] = []
    for file in _files(path):
        code = file.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.ClassDef) and node.name == cls:
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == name:
                        found.append(ast.get_source_segment(code, item) or "")
    assert len(found) == 1, f"{path} has {len(found)} {cls}.{name}, not one"
    return found[0]


def _function_source(path: str, name: str) -> str:
    found: list[str] = []
    for file in _files(path):
        code = file.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                found.append(ast.get_source_segment(code, node) or "")
    assert len(found) == 1, f"{path} has {len(found)} functions named {name}, not one"
    return found[0]


def _subscription() -> dict[str, Any]:
    from tests._push_support import subscription

    return subscription("one")


ENV_PROACTIVE = "EMBODIMENT_PROACTIVE_TURNS"


#: The switches whose words the rollout's table states (push is named where it is imported).
_SWITCHES = (
    ENV_PROACTIVE,
    run_claims.ENV_RUN_CLAIM_CHECK,
    inlet_module.ENV_EVENT_INLET,
    cs.ENV_CONTEXT_STRIP,
)


_HOST = "gwen.example.test"


_STATUS_CHAIN = re.compile(r'status(?:\(\))?((?:\["[a-z_]+"\])+)')


def _row(text: str, name: str) -> list[str]:
    """The cells of the settings table's row whose first cell names *name*."""
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if line.startswith("| ") and len(cells) == 3 and f"`{name}`" in cells[0]:
            return cells
    raise AssertionError(f"no settings row for {name}")


def _default(text: str, name: str) -> str:
    return _row(text, name)[1]


def _effect(text: str, name: str) -> str:
    return _row(text, name)[2]


def _bold_switch(on: bool) -> str:
    return "**on**" if on else "**off**"


def _on_words(effect: str) -> set[str]:
    found = re.search(r"`on` \(also ((?:`[a-z0-9]+`(?:, )?)+)\)", effect)
    assert found is not None, effect
    return {"on", *re.findall(r"`([a-z0-9]+)`", found.group(1))}


#: The sentence the documents use for a switch's off words (review S11 of PR 133).
_OFF_SENTENCE = re.compile(
    r"((?:`[a-z0-9]+`(?:, | and )?)+) are valid and off; only a value in neither list reads"
)


#: What the documents said before S11: every value but an on word read ``switch_valid`` false.
_WRONG_OFF = re.compile(
    r"any other value is (?:also )?off(?: and| with)[^.;]{0,60}switch_valid", re.I
)


_SWITCH_DOCUMENTS = (
    "docs/rollout-d5.md",
    "README.md",
    "CLAUDE.md",
    "embodiment/explain/catalog",
)


def _off_words(effect: str) -> set[str]:
    found = _OFF_SENTENCE.search(effect)
    assert found is not None, effect
    return set(re.findall(r"`([a-z0-9]+)`", found.group(1)))


def _statuses(harness: Any, tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """A daemon's status with push on (a fake sender, nothing sent) and one with it off."""
    from tests.test_http_push_fakes import FakeSender

    w = base._world(harness, tmp_path / "on", public_hostname=_HOST, web_push=True)
    w.app._push.service._sender = FakeSender()
    off = base._world(harness, tmp_path / "off").app.status()
    return w.app.status(), off


def _has(status: Any, path: tuple[str, ...]) -> bool:
    node = status
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def _keys_within(block: Any) -> set[str]:
    """A block's keys and the keys of each dict directly inside it."""
    if not isinstance(block, dict):
        return set()
    inner = {k for v in block.values() if isinstance(v, dict) for k in v}
    return set(block) | inner


def _listed_counters(section: str) -> dict[str, list[str]]:
    """``- `block`: `a`, `b` ...`` bullets, each a block and the names listed after it."""
    listed: dict[str, list[str]] = {}
    for bullet in re.split(r"\n- ", "\n" + section)[1:]:
        head = re.match(r"`([a-z_]+)`: ", bullet)
        if head:
            listed[head.group(1)] = re.findall(r"`([a-z_]+)`", bullet[head.end() :])
    return listed
