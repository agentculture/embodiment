"""The rollout document, and what the documents say of the off words."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import inlet as inlet_module
from embodiment.daemon import context_strip as cs
from embodiment.runs import claims as run_claims
from tests import _d5_release_support as support
from tests import test_daemon_arrival_turns as base
from tests._d5_release_support import (
    _HOST,
    _OFF_SENTENCE,
    _ROLLOUT,
    _ROOT,
    _STATUS_CHAIN,
    _SWITCH_DOCUMENTS,
    _SWITCHES,
    _WRONG_OFF,
    ENV_PROACTIVE,
    _bold_switch,
    _default,
    _effect,
    _files,
    _has,
    _keys_within,
    _listed_counters,
    _off_words,
    _on_words,
    _statuses,
)

harness = support.harness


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


def test_no_document_says_an_off_word_reads_switch_valid_false() -> None:
    """Review S11 of PR 133: the code reads `0`, `off`, `false` and `no` as valid and off."""
    for path in _SWITCH_DOCUMENTS:
        for file in _files(path):
            flat = " ".join(file.read_text(encoding="utf-8").split())
            assert _WRONG_OFF.search(flat) is None, file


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
