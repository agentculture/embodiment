"""The D5 release (plan task t25): what ``status`` counts, the declared codes, the realtime
path left alone, the state files' format versions and the written rollout.

Each section is one acceptance criterion of the task. Fakes only; nothing here touches a
running service.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from embodiment.arrivals import default as arrivals_default
from embodiment.arrivals import inlet as inlet_module
from embodiment.arrivals import store as arrivals_store
from embodiment.daemon import context_strip as cs
from embodiment.explain.catalog import ENTRIES
from embodiment.push import keys as push_keys
from embodiment.push import subscriptions as push_subscriptions
from embodiment.runs import book as run_book
from embodiment.runs import claims as run_claims
from tests import test_daemon_arrival_turns as base
from tests.test_context_strip import GOLF, FakeEmbedder, _strip
from tests.test_daemon_app import harness as _harness

harness = _harness

_ROOT = Path(__file__).resolve().parent.parent
_ROLLOUT = _ROOT / "docs" / "rollout-d5.md"

# ── criterion 1: status counts what D5 adds ──────────────────────────────────────────


class TestStatusCounts:
    def test_arrivals_block_counts_the_store(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        event = {"id": "wf-1", "source": "relay", "type": "t", "text": "x", "level": "normal"}
        w.app.controls().event_inlet(event)
        w.app.controls().event_inlet(event)
        block = w.app.status()["arrivals"]
        assert block["enabled"] is True
        assert block["kept"] == 1
        assert block["unseen"] == 1
        assert block["duplicates"] == 1

    def test_arrivals_block_says_off_without_a_store(self, harness: Any) -> None:
        h = harness()
        h.app._arrivals = None
        h.app._runs = None
        assert h.app.status()["arrivals"] == {"enabled": False}

    def test_the_strip_block_is_present_and_carries_no_context(
        self, harness: Any, tmp_path: Path
    ) -> None:
        w = base._world(harness, tmp_path)
        block = w.app.status()["context_strip"]
        assert block["reads"] == 0
        assert block["enabled"] in (True, False)
        assert "points" not in block

    def test_every_d5_block_is_in_status(self, harness: Any, tmp_path: Path) -> None:
        w = base._world(harness, tmp_path)
        status = w.app.status()
        for key in (
            "runs",
            "inlet",
            "arrivals",
            "proactive",
            "arrival_audio",
            "push",
            "context_strip",
        ):
            assert key in status, key

    def test_strip_counts_reads_and_each_failure_code(self) -> None:
        records: list[tuple[str, str]] = []
        strip = _strip([GOLF], FakeEmbedder(fail=True), records=records)
        strip.read()
        strip.read()
        block = strip.status()
        assert block["reads"] == 2
        assert block["refreshes"] == 2  # an unavailable answer is tried again at the next read
        assert block["state"] == cs.STATE_UNAVAILABLE
        assert block["embed_failures"] >= 1
        assert block["failures"] == {cs.STRIP_EMBED_FAILED: 2}

    def test_strip_counts_a_missing_embedder(self) -> None:
        strip = cs.ContextStrip(
            source=lambda: [GOLF], embed=None, record=lambda c, r: None, enabled=True
        )
        strip.read()
        block = strip.status()
        assert block["enabled"] is True
        assert block["embedder"] is False
        assert block["failures"] == {cs.STRIP_NO_EMBEDDER: 1}

    def test_strip_counts_a_source_that_raises(self) -> None:
        def broken() -> list[str]:
            raise OSError("down")

        strip = cs.ContextStrip(source=broken, embed=None, record=lambda c, r: None, enabled=True)
        strip.read()
        assert strip.status()["failures"][cs.STRIP_REFRESH_FAILED] == 1


# ── criterion 1: every code D5 adds is declared ───────────────────────────────────────

#: The modules D5 added, whose module-level code constants are all D5's.
_D5_MODULES = (
    "embodiment/runs/book.py",
    "embodiment/runs/config.py",
    "embodiment/runs/control.py",
    "embodiment/runs/control_answer.py",
    "embodiment/runs/control_common.py",
    "embodiment/runs/control_read.py",
    "embodiment/runs/follow.py",
    "embodiment/runs/gate.py",
    "embodiment/runs/lane.py",
    "embodiment/runs/lane_common.py",
    "embodiment/runs/lane_loop.py",
    "embodiment/runs/lane_stop.py",
    "embodiment/runs/lane_submit.py",
    "embodiment/runs/tool.py",
    "embodiment/push/service.py",
    "embodiment/push/subscriptions.py",
    "embodiment/arrivals/inlet.py",
    "embodiment/arrivals/inlet_common.py",
    "embodiment/arrivals/inlet_default.py",
    "embodiment/daemon/arrival_turns.py",
    "embodiment/daemon/arrival_turns_types.py",
    "embodiment/daemon/arrival_voice.py",
    "embodiment/daemon/arrival_voice_types.py",
    "embodiment/daemon/context_strip.py",
    "embodiment/daemon/push_relay.py",
    "embodiment/decider.py",
    "embodiment/http/run_routes.py",
    "embodiment/http/push_routes.py",
)
_CODE = re.compile(r"^[a-z]+(-[a-z0-9]+)+$")
#: Names the modules share with older code: not D5's to declare.
_NOT_D5_CODES = {"http-bad-request", "http-unknown-route", "http-method-not-allowed"}


def _constants(path: str) -> Iterator[tuple[str, str]]:
    tree = ast.parse((_ROOT / path).read_text(encoding="utf-8"))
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
    "app-arrival-tone-failed": "embodiment/daemon/arrival_voice_types.py",
    "app-arrival-audio-fault": "embodiment/daemon/arrival_voice_types.py",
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
    "inlet-reserved-source": "embodiment/arrivals/inlet_common.py",
    "run-refused-read-timeout": "embodiment/runs/control_common.py",
}


class TestCodesAreDeclared:
    @pytest.mark.parametrize("code", sorted(_NAMED))
    def test_a_reported_code_is_a_named_constant_of_its_module(self, code: str) -> None:
        assert code in {v for _, v in _constants(_NAMED[code])}

    def test_the_explain_root_names_every_code_d5_adds(self) -> None:
        root = ENTRIES[()]
        missing = sorted(code for code in _d5_codes() if f"`{code}`" not in root)
        assert missing == []

    def test_the_record_calls_of_d5_modules_never_pass_a_literal_code(self) -> None:
        """A failure path records a declared constant, never a string typed at the call."""
        literal: list[str] = []
        for path in _D5_MODULES + ("embodiment/daemon/inlet_host.py", "embodiment/silence.py"):
            tree = ast.parse((_ROOT / path).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and node.args and _records(node.func):
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        literal.append(f"{path}:{node.lineno}")
        assert literal == []


def _records(func: ast.expr) -> bool:
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return bool(re.search(r"record|degrad", name))


# ── criterion 2: the realtime path is not changed by D5 ───────────────────────────────

#: Hashes of the source as it was at 0.26.0 (the commit D5 started from).
_EARS_THREAD = "46124a509a12c06a9d3cde5d3633f7a21b1ac45715849d3aabe7e1607b9979d2"
_ON_EVENT = "8b3ba26a1b2fa678f455aabe4efbd98f9e079401ba76dd67666f5143242ccb29"
_BARGE_IN = "5ec66312f04629ef8eec906c6d43505514d9137dc8a53c523ca1be414e58cda6"
_LOOP_CALL = "bb20fb4d8837f981046ef105d1c2d172003ec7cdf3e130ede1e947e8fae62a6f"
_MESH_CLIENT = "beb90fa487edb649fb411d34ab34ce24539400d6ea6e82be16731d575bf5239a"
#: The helpers those paths call, each checked unchanged against 0.26.0 (commit 2148b80)
#: when this pin was added: the same source then and now, so this is that source's hash.
_HELPERS = (
    (
        "embodiment/daemon/app_dx_barge.py",
        "_BargeMixin",
        "_supersede_turn_in_flight",
        "86b9eafe5a29e5c167ca46c95e440e8fc09e409248244bd8449dc814d7bf171d",
    ),
    (
        "embodiment/daemon/app_dx_turn.py",
        "_TurnMixin",
        "submit_transcript",
        "a4f892e5bbe3f726390c8554441e4a20d7aaa8d6cde88814e2261fd80a0ede7c",
    ),
    (
        "embodiment/daemon/app_dx_lifecycle.py",
        "_LifecycleMixin",
        "_bounded",
        "18121ca1b1ee58c91032ef0f6d2f8f03ace0e1d42721049dd667353a2326dd37",
    ),
    (
        "embodiment/voice.py",
        "Voice",
        "on_speech_started",
        "f281deeb99054fb4aa472fa8c574c9f5af4a1f630d19e0e6c17c510c371304db",
    ),
    (
        "embodiment/audio/host.py",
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
    code = (_ROOT / path).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == name:
                    return ast.get_source_segment(code, item) or ""
    raise AssertionError(f"{path} has no {cls}.{name}")


def _function_source(path: str, name: str) -> str:
    code = (_ROOT / path).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(code, node) or ""
    raise AssertionError(f"{path} has no function {name}")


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


class TestTheRunClaimCheckDocuments:
    @pytest.mark.parametrize("doc", ["CLAUDE.md", "README.md", "docs/rollout-d5.md", "explain"])
    def test_the_run_claim_check_is_described_as_built_and_measured(self, doc: str) -> None:
        """Review finding 6: the measurement was run (2026-12-15), and a correction is attached
        to the reply it names by reference, not to whatever reply it follows."""
        text = ENTRIES[()] if doc == "explain" else (_ROOT / doc).read_text(encoding="utf-8")
        flat = " ".join(text.split())
        assert "2026-12-15-reply-claims.md" in flat
        assert "not yet run" not in flat
        assert "follows the reply" not in flat
        assert "the reply it corrects" in flat


# ── criterion 3: the state files carry format versions ────────────────────────────────


class TestStateFilesAreVersioned:
    def test_the_run_book_writes_its_version(self, tmp_path: Path) -> None:
        path = tmp_path / run_book.RUNS_NAME
        book = run_book.RunBook(path)
        assert book.plan("c1", key="k1", request={"task": "t"}).ok
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == run_book.FORMAT_VERSION == 1

    def test_the_arrivals_store_writes_format_2(self, tmp_path: Path) -> None:
        path = tmp_path / arrivals_store.ARRIVALS_NAME
        store = arrivals_store.ArrivalStore(path)
        assert store.add("e1", arrivals_store.NORMAL, "relay", "text", 1_800_000_000.0).ok
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == arrivals_store.FORMAT_VERSION == 2

    def test_a_file_of_another_version_is_set_aside_not_read(self, tmp_path: Path) -> None:
        path = tmp_path / arrivals_store.ARRIVALS_NAME
        path.write_text(json.dumps({"version": 99, "arrivals": {}}), encoding="utf-8")
        store = arrivals_store.ArrivalStore(path)
        assert store.list() == []
        assert (tmp_path / f"{arrivals_store.ARRIVALS_NAME}.unreadable").exists()

    def test_the_default_conversation_writes_format_1(self, tmp_path: Path) -> None:
        path = tmp_path / arrivals_default.DEFAULT_NAME
        assert arrivals_default.DefaultConversation(path).set("c1", arrivals_default.SET_BY_MOVE)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == arrivals_default.FORMAT_VERSION == 1

    def test_the_push_files_write_theirs(self, tmp_path: Path) -> None:
        keys = push_keys.VapidKeys(tmp_path / push_keys.VAPID_NAME)
        assert keys.ok
        subs = push_subscriptions.SubscriptionStore(
            tmp_path / push_subscriptions.SUBSCRIPTIONS_NAME
        )
        assert subs.add(_subscription()).ok
        vapid = json.loads((tmp_path / push_keys.VAPID_NAME).read_text(encoding="utf-8"))
        saved = json.loads(
            (tmp_path / push_subscriptions.SUBSCRIPTIONS_NAME).read_text(encoding="utf-8")
        )
        assert vapid["version"] == push_keys.FORMAT_VERSION
        assert saved["version"] == push_subscriptions.FORMAT_VERSION

    def test_the_rollout_names_each_version(self) -> None:
        text = _ROLLOUT.read_text(encoding="utf-8")
        for name, version in (
            (run_book.RUNS_NAME, run_book.FORMAT_VERSION),
            (arrivals_store.ARRIVALS_NAME, arrivals_store.FORMAT_VERSION),
            (push_keys.VAPID_NAME, push_keys.FORMAT_VERSION),
            (push_subscriptions.SUBSCRIPTIONS_NAME, push_subscriptions.FORMAT_VERSION),
            (arrivals_default.DEFAULT_NAME, arrivals_default.FORMAT_VERSION),
        ):
            row = next(line for line in text.splitlines() if f"`{name}`" in line)
            assert f"| {version} |" in row, name


def _subscription() -> dict[str, Any]:
    from tests._push_support import subscription

    return subscription("one")


# ── criterion 3: the written rollout and roll back ────────────────────────────────────


class TestTheRolloutDocument:
    @pytest.fixture(scope="class")
    def text(self) -> str:
        return _ROLLOUT.read_text(encoding="utf-8")

    def test_it_names_every_setting_d5_reads(self, text: str) -> None:
        from embodiment.daemon import arrival_turns, arrival_voice, push_relay
        from embodiment.runs import config

        for name in (
            config.ENV_AGENT,
            config.ENV_HARNESS,
            config.ENV_REPOS,
            config.ENV_SOCKET,
            config.ENV_DECIDER_DOMAIN,
            arrival_turns.ENV_PROACTIVE_TURNS,
            arrival_voice.ENV_SPEECH_LEVEL,
            push_relay.ENV_WEB_PUSH,
            push_relay.ENV_PUBLIC_HOSTNAME,
            run_claims.ENV_RUN_CLAIM_CHECK,
            inlet_module.ENV_EVENT_INLET,
            cs.ENV_CONTEXT_STRIP,
        ):
            assert f"`{name}`" in text, name

    def test_each_default_it_states_is_the_codes(self, text: str) -> None:
        """The second column of the settings table, read against the code's own default."""
        from embodiment.daemon import arrival_voice, push_relay
        from embodiment.daemon.app import AppConfig
        from embodiment.runs import config

        code = AppConfig()
        assert _default(text, ENV_PROACTIVE).startswith(_bold_switch(code.proactive_turns))
        assert _default(text, push_relay.ENV_WEB_PUSH).startswith(_bold_switch(code.web_push))
        inlet = _default(text, inlet_module.ENV_EVENT_INLET)
        assert inlet.startswith(_bold_switch(code.event_inlet))
        strip = _default(text, cs.ENV_CONTEXT_STRIP)
        assert strip.startswith(_bold_switch(code.context_strip))
        assert cs.strip_switch(None) is code.context_strip
        claim_check = _default(text, run_claims.ENV_RUN_CLAIM_CHECK)
        assert claim_check.startswith(_bold_switch(code.run_claim_check))
        assert run_claims.claim_check_switch(None) is code.run_claim_check
        speech = _default(text, arrival_voice.ENV_SPEECH_LEVEL)
        assert speech.startswith(f"**{arrival_voice.DEFAULT_SPEECH_LEVEL}**")
        assert code.speech_level == arrival_voice.DEFAULT_SPEECH_LEVEL
        domain = _default(text, config.ENV_DECIDER_DOMAIN)
        assert domain == f"`{config.DEFAULT_DECIDER_DOMAIN}`"
        assert config.RunsConfig.from_env({}).decider_domain == config.DEFAULT_DECIDER_DOMAIN

    def test_the_settings_left_unset_are_off_as_it_says(self, text: str) -> None:
        from embodiment.daemon import push_relay
        from embodiment.daemon.app import AppConfig
        from embodiment.runs import config

        assert config.RunsConfig.from_env({}).enabled is False
        assert "the runs lane is off" in _default(text, config.ENV_AGENT)
        assert config.RunsConfig.from_env({}).socket is None
        assert _default(text, config.ENV_SOCKET).startswith("unset")
        assert AppConfig().public_hostname is None
        assert _default(text, push_relay.ENV_PUBLIC_HOSTNAME).startswith("unset")
        flat = " ".join(text.split())
        assert "Every lane is off by default" in flat

    def test_the_words_that_turn_a_switch_on_are_the_codes(self, text: str) -> None:
        from embodiment.daemon import arrival_turns, push_relay

        for name in (*_SWITCHES, push_relay.ENV_WEB_PUSH):
            words = _on_words(_effect(text, name))
            assert words == set(inlet_module.ON_WORDS), name
            assert words == set(arrival_turns._ON_WORDS), name
            assert words == set(push_relay._ON_WORDS), name
            assert words == set(run_claims.ON_WORDS), name

    def test_the_words_that_keep_a_switch_off_are_the_codes(self, text: str) -> None:
        """Review S11 of PR 133: `0`, `off`, `false` and `no` are valid and off; only a value
        in neither list reads ``switch_valid`` false."""
        from embodiment.daemon import arrival_turns, push_relay

        for name in (*_SWITCHES, push_relay.ENV_WEB_PUSH):
            words = _off_words(_effect(text, name))
            assert words == set(inlet_module.OFF_WORDS), name
            assert words == set(arrival_turns._OFF_WORDS), name
            assert words == set(push_relay._OFF_WORDS), name
            assert words == set(run_claims.OFF_WORDS), name

    def test_an_off_word_is_valid_in_the_code(self) -> None:
        from embodiment.daemon import arrival_turns, push_relay

        for word in run_claims.OFF_WORDS:
            assert arrival_turns.proactive_switch_valid(word) is True, word
            assert push_relay.push_switch_valid(word) is True, word
            assert run_claims.claim_check_switch_valid(word) is True, word
            assert inlet_module.inlet_switch_valid(word) is True, word
            assert cs.strip_switch_valid(word) is True, word
        assert run_claims.claim_check_switch_valid("maybe") is False

    def test_the_speech_levels_it_names_are_the_codes(self, text: str) -> None:
        from embodiment.daemon import arrival_voice

        effect = _effect(text, arrival_voice.ENV_SPEECH_LEVEL)
        for level in arrival_voice._CAPS:
            assert f"`{level}`" in effect, level
        assert arrival_voice.speech_level_cap("off").levels == frozenset()
        assert arrival_voice.speech_level_cap("loud").levels == frozenset()

    def test_the_proactive_cap_it_states_is_the_codes(self, text: str) -> None:
        from embodiment.daemon import arrival_turns

        minutes = int(arrival_turns.ARRIVAL_TURN_WINDOW_S // 60)
        cap = f"at most {arrival_turns.MAX_ARRIVAL_TURNS} per {minutes} minutes"
        assert cap in _effect(text, ENV_PROACTIVE)

    def test_the_strip_paragraph_says_what_main_reads_with_no_backend(self, text: str) -> None:
        """``main()`` always binds the embedder client, so with the switch on and no embedding
        backend the strip reads unavailable, counting embed failures; off, it reads off."""
        flat = " ".join(text.split())
        assert f'`state: "{cs.STATE_UNAVAILABLE}"`' in flat
        assert f'`state: "{cs.STATE_OFF}"`' in flat
        assert "`embed_failures`" in flat
        assert f"`{cs.STRIP_EMBED_FAILED}`" in flat
        assert '`status["context_strip"]["embedder"]`' in flat

    def test_it_covers_rollout_rollback_and_never(self, text: str) -> None:
        for heading in (
            "## The settings, and what each one does by default",
            "## The state files",
            "## The order to turn things on",
            "## Rolling back",
            "## What an operator must never do",
        ):
            assert heading in text

    def test_it_says_the_strip_is_built_and_the_run_is_not_verified(self, text: str) -> None:
        flat = " ".join(text.split())
        assert "is not built yet" not in flat
        assert "The picture is not built" not in flat
        assert "the live picture is NOT VERIFIED" in flat
        assert "NOT VERIFIED" in flat

    def test_it_names_no_machine_no_dot_path_and_no_token(self, text: str) -> None:
        assert not re.search(r"(?:~|/home/[a-z]+)/\.[a-z]", text)
        assert not re.search(r"\b[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\b", text)
        assert not re.search(r"[A-Za-z0-9_-]{32,}", text)
        assert "thor" in text

    def test_every_status_path_it_tells_the_operator_to_read_exists(
        self, harness: Any, tmp_path: Path, text: str
    ) -> None:
        """Each ``status["a"]["b"]...`` chain in the document, nested keys included, is a
        path in a daemon's status (push read once on and once off)."""
        on, off = _statuses(harness, tmp_path)
        paths = {tuple(re.findall(r'\["([a-z_]+)"\]', m)) for m in _STATUS_CHAIN.findall(text)}
        assert len(paths) > 10
        missing = [p for p in sorted(paths) if not (_has(on, p) or _has(off, p))]
        assert missing == []

    def test_every_counter_it_lists_under_a_status_key_exists(
        self, harness: Any, tmp_path: Path, text: str
    ) -> None:
        """Each backticked name in "What each status key counts" is a key of that block or
        of a dict inside it."""
        on, off = _statuses(harness, tmp_path)
        section = text.split("## What each status key counts", 1)[1].split("\n## ", 1)[0]
        listed = _listed_counters(section)
        assert set(listed) >= {"inlet", "arrivals", "proactive", "push", "runs"}
        missing = [
            f"{block}.{name}"
            for block, names in listed.items()
            for name in names
            if name not in _keys_within(on[block]) | _keys_within(off[block])
        ]
        assert missing == []

    def test_a_released_daemon_with_the_public_hostname_reads_as_step_one_says(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """The live unit sets the public hostname for the page: with no D5 setting, every
        lane step 1 checks reads off."""
        status = base._world(
            harness, tmp_path, released_defaults=True, public_hostname=_HOST
        ).app.status()
        assert status["proactive"]["enabled"] is False
        assert status["arrival_audio"]["enabled"] is False
        assert status["push"]["enabled"] is False
        assert status["run_claims"]["enabled"] is False
        assert status["inlet"]["enabled"] is False
        assert status["context_strip"]["enabled"] is False

    def test_step_one_names_every_switch_the_released_daemon_reads_off(self, text: str) -> None:
        step = " ".join(text.split("1. **Install 0.28.0", 1)[1].split("\n2. ", 1)[0].split())
        for block in ("proactive", "arrival_audio", "push", "run_claims", "inlet", "context_strip"):
            assert f'`status["{block}"]["enabled"]`' in step, block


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
    "embodiment/explain/catalog.py",
    "embodiment/explain/catalog_root_a.py",
    "embodiment/explain/catalog_root_b.py",
    "embodiment/explain/catalog_commands.py",
)


def _off_words(effect: str) -> set[str]:
    found = _OFF_SENTENCE.search(effect)
    assert found is not None, effect
    return set(re.findall(r"`([a-z0-9]+)`", found.group(1)))


def test_no_document_says_an_off_word_reads_switch_valid_false() -> None:
    """Review S11 of PR 133: the code reads `0`, `off`, `false` and `no` as valid and off."""
    for path in _SWITCH_DOCUMENTS:
        flat = " ".join((_ROOT / path).read_text(encoding="utf-8").split())
        assert _WRONG_OFF.search(flat) is None, path


def test_the_changelog_entry_says_the_off_words() -> None:
    text = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    entry = text.split("## [0.27.0]", 1)[1].split("\n## [", 1)[0]
    flat = " ".join(entry.split())
    assert _WRONG_OFF.search(flat) is None
    assert _OFF_SENTENCE.search(flat) is not None


def test_the_unreleased_entry_says_the_strip_switch_and_its_off_words() -> None:
    text = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    entry = text.split("## [0.28.0]", 1)[1].split("\n## [", 1)[0]
    flat = " ".join(entry.split())
    assert f"`{cs.ENV_CONTEXT_STRIP}`" in flat
    assert _WRONG_OFF.search(flat) is None
    assert _OFF_SENTENCE.search(flat) is not None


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
