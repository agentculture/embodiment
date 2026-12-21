"""The event inlet is off until the operator turns it on (owner decision, 2026-12-16).

``EMBODIMENT_EVENT_INLET`` is the switch, off by default like every D5 lane. With it off, a
start reads and writes no credential file, so an upgrade writes nothing new into the state
directory and the inlet refuses every caller. With it on, the credential is read, or minted
at that start. Review S2 of PR 133: 0.27.0 minted the file at the first start with no setting.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import inlet as il
from embodiment.daemon import app as app_module
from embodiment.http import guard as g
from tests.test_arrivals_inlet import Rig

CREDENTIAL = g.INLET_CREDENTIAL_FILENAME
INLET = "inlet"
STATE_ENV = "EMBODIMENT_STATE_DIR"


class TestTheSwitch:
    def test_unset_is_off(self) -> None:
        assert il.inlet_switch(None) is False

    @pytest.mark.parametrize("word", ["on", "1", "true", "yes", " ON "])
    def test_an_on_word_turns_it_on(self, word: str) -> None:
        assert il.inlet_switch(word) is True

    @pytest.mark.parametrize("word", ["0", "off", "false", "no", ""])
    def test_an_off_word_is_off_and_valid(self, word: str) -> None:
        assert il.inlet_switch(word) is False
        assert il.inlet_switch_valid(word) is True

    def test_a_word_in_neither_list_is_off_and_not_valid(self) -> None:
        assert il.inlet_switch("maybe") is False
        assert il.inlet_switch_valid("maybe") is False

    def test_its_words_are_the_other_switches_words(self) -> None:
        from embodiment.daemon import arrival_turns

        assert il.ON_WORDS == arrival_turns._ON_WORDS
        assert il.OFF_WORDS == arrival_turns._OFF_WORDS

    def test_the_app_config_has_it_off(self) -> None:
        assert app_module.AppConfig().event_inlet is False
        assert app_module.AppConfig().event_inlet_valid is True


class TestStatusSaysIt:
    def test_an_inlet_that_was_not_turned_on_reads_off(self, tmp_path: Path) -> None:
        block = Rig(tmp_path).inlet.status()
        assert block["enabled"] is False
        assert block["switch"] == il.ENV_EVENT_INLET
        assert block["switch_valid"] is True
        assert block["turn_on_with"] == f"{il.ENV_EVENT_INLET}=on"

    def test_one_that_was_reads_on(self, tmp_path: Path) -> None:
        assert Rig(tmp_path, enabled=True).inlet.status()["enabled"] is True

    def test_an_invalid_word_is_shown(self, tmp_path: Path) -> None:
        assert Rig(tmp_path, switch_valid=False).inlet.status()["switch_valid"] is False


def started(monkeypatch: pytest.MonkeyPatch, state: Path, word: Any = None) -> Any:
    monkeypatch.setenv(STATE_ENV, str(state))
    if word is None:
        monkeypatch.delenv(il.ENV_EVENT_INLET, raising=False)
    else:
        monkeypatch.setenv(il.ENV_EVENT_INLET, word)
    return app_module.main()


class TestAStartWithNoSetting:
    def test_it_writes_no_credential_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = started(monkeypatch, tmp_path / "state")
        try:
            assert not (tmp_path / "state" / CREDENTIAL).exists()
        finally:
            application.close(deadline=2.0)

    def test_status_reads_the_inlet_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = started(monkeypatch, tmp_path / "state")
        try:
            assert application.status()[INLET]["enabled"] is False
        finally:
            application.close(deadline=2.0)

    def test_an_off_word_writes_none_either(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = started(monkeypatch, tmp_path / "state", "off")
        try:
            assert not (tmp_path / "state" / CREDENTIAL).exists()
        finally:
            application.close(deadline=2.0)

    def test_an_invalid_word_is_off_and_status_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = started(monkeypatch, tmp_path / "state", "maybe")
        try:
            assert not (tmp_path / "state" / CREDENTIAL).exists()
            assert application.status()[INLET]["switch_valid"] is False
        finally:
            application.close(deadline=2.0)


class TestTheCredentialForAStart:
    def test_off_reads_nothing_even_when_a_file_is_there(self, tmp_path: Path) -> None:
        minted = g.load_or_create_inlet_credential(tmp_path)
        found = app_module.inlet_credential_for(tmp_path, enabled=False)
        assert minted.secret
        assert found is None

    def test_off_leaves_the_file_as_it_is(self, tmp_path: Path) -> None:
        minted = g.load_or_create_inlet_credential(tmp_path)
        app_module.inlet_credential_for(tmp_path, enabled=False)
        assert (tmp_path / CREDENTIAL).read_text(encoding="utf-8").strip() == minted.secret

    def test_on_mints_it(self, tmp_path: Path) -> None:
        found = app_module.inlet_credential_for(tmp_path, enabled=True)
        assert found is not None
        assert found.code == g.INLET_CREDENTIAL_CREATED_CODE
        assert (tmp_path / CREDENTIAL).stat().st_mode & 0o777 == 0o600

    def test_on_reads_the_one_that_is_there(self, tmp_path: Path) -> None:
        minted = g.load_or_create_inlet_credential(tmp_path)
        found = app_module.inlet_credential_for(tmp_path, enabled=True)
        assert found is not None
        assert found.secret == minted.secret

    def test_a_guard_with_no_credential_refuses_the_one_on_disk(self, tmp_path: Path) -> None:
        """Turned off again after use: the file stays, and it no longer opens the inlet."""
        from tests._http_inlet_support import INSTALL, bearer, request_headers

        minted = g.load_or_create_inlet_credential(tmp_path)
        guard = g.Guard(g.GuardConfig(install_secret=INSTALL, inlet_credential=""))
        headers = request_headers(**bearer(minted.secret))
        decision = guard.check("POST", g.INLET_ROUTE, headers)
        assert decision.allowed is False
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE


class TestAStartWithTheInletOn:
    def test_it_mints_the_credential_and_scrubs_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = started(monkeypatch, tmp_path / "state", "on")
        try:
            credential = (tmp_path / "state" / CREDENTIAL).read_text(encoding="utf-8").strip()
            assert credential
            scrubbed = application._scrub_reply(f"a {credential} b")
            assert scrubbed == f"a {app_module.REPLY_REDACTED} b"
            assert application.status()[INLET]["enabled"] is True
        finally:
            application.close(deadline=2.0)
