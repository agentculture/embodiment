"""Reply claims: spoken words, switch, fixture, codes (split from ``test_runs_claims.py``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.runs import replies as replies_module
from tests._package_sources import PackageSources
from tests._runs_claims_support import (
    FIXTURE,
    VOICE_TURN,
    C,
    Decider,
    Host,
    Lane,
    _check,
    _drain,
    _reply,
)

# ── spoken corrections ───────────────────────────────────────────────────────────────


class TestSpoken:
    def test_a_spoken_turn_with_live_voice_offers_the_words(self) -> None:
        host = Host(live=True)
        check = _check(host=host)
        check.after_reply(Lane(), _reply(turn=VOICE_TURN, spoken=True))
        _drain(check)
        check.pump()
        assert " ".join(host.said) == replies_module.claim_correction("en")  # by sentence
        assert check.status()["spoken"] == {C.SPOKEN: 1}

    def test_a_typed_turn_is_not_spoken(self) -> None:
        host = Host(live=True)
        check = _check(host=host)
        check.after_reply(Lane(), _reply())
        _drain(check)
        check.pump()
        assert host.said == []

    def test_no_words_with_live_voice_off(self) -> None:
        host = Host(live=False)
        check = _check(host=host)
        check.after_reply(Lane(), _reply(turn=VOICE_TURN, spoken=True))
        _drain(check)
        assert host.said == []
        assert check.status()["spoken"] == {C.VOICE_OFF: 1}

    def test_the_words_wait_for_the_floor_then_go_after_the_window(self) -> None:
        clock = [1000.0]
        host = Host(live=True, floor=True)
        check = _check(host=host, wall=lambda: clock[0])
        check.after_reply(Lane(), _reply(turn=VOICE_TURN, spoken=True))
        _drain(check)
        check.pump()
        assert host.said == []
        clock[0] += C.CORRECTION_SPEECH_WINDOW_S + 1
        check.pump()
        assert host.said == []
        assert check.status()["spoken"] == {C.OUTSIDE_WINDOW: 1}

    def test_the_words_go_once_the_floor_is_free(self) -> None:
        host = Host(live=True, floor=True)
        check = _check(host=host)
        check.after_reply(Lane(), _reply(turn=VOICE_TURN, spoken=True))
        _drain(check)
        check.pump()
        host.floor = False
        check.pump()
        assert " ".join(host.said) == replies_module.claim_correction("en")


# ── the switch and status ────────────────────────────────────────────────────────────


class TestTheSwitch:
    @pytest.mark.parametrize("value", ["on", "1", "true", "yes", " ON "])
    def test_the_words_that_turn_it_on(self, value: str) -> None:
        assert C.claim_check_switch(value) is True
        assert C.claim_check_switch_valid(value) is True

    @pytest.mark.parametrize("value", [None, "", "off", "0", "false", "no"])
    def test_off_and_valid(self, value: Optional[str]) -> None:
        assert C.claim_check_switch(value) is False
        assert C.claim_check_switch_valid(value) is True

    def test_an_unknown_value_is_off_and_invalid(self) -> None:
        assert C.claim_check_switch("enable") is False
        assert C.claim_check_switch_valid("enable") is False

    def test_the_same_words_as_the_proactive_switch(self) -> None:
        for word in ("on", "1", "true", "yes", "off", "0", "false", "no", "maybe"):
            assert C.claim_check_switch(word) == arrival_turns_module.proactive_switch(word)

    def test_status_says_off_and_what_turns_it_on(self) -> None:
        status = C.ClaimCheck(None).status()
        assert status["enabled"] is False
        assert status["switch"] == C.ENV_RUN_CLAIM_CHECK == "EMBODIMENT_RUN_CLAIM_CHECK"
        assert status["turn_on_with"] == "EMBODIMENT_RUN_CLAIM_CHECK=on"
        assert status["state"].startswith("off")
        assert C.ENV_RUN_CLAIM_CHECK in status["state"]

    def test_status_says_the_lane_is_needed(self) -> None:
        status = C.ClaimCheck(None, enabled=True, lane_on=False).status()
        assert status["enabled"] is True
        assert "runs lane" in status["state"]

    def test_status_has_every_counter(self) -> None:
        status = _check().status()
        for key in (
            "asked",
            "claims",
            "clear",
            "undecided",
            "dropped_full",
            "corrections_written",
            "last_latency_s",
        ):
            assert key in status, key
        assert status["threshold"] == C.CLAIM_THRESHOLD
        assert status["state"] == "on"


# ── the measurement's list ───────────────────────────────────────────────────────────


class TestTheFixture:
    def _rows(self) -> list[dict[str, Any]]:
        return json.loads(FIXTURE.read_text(encoding="utf-8"))["sentences"]

    def test_it_has_at_least_sixty_rows_each_complete(self) -> None:
        rows = self._rows()
        assert len(rows) >= 60
        for row in rows:
            assert set(row) == {"reply", "language", "expected", "source"}
            assert row["expected"] in (C.EXPECT_CLAIMS, C.EXPECT_CLEAR)
            assert row["reply"].strip()
            assert row["source"].strip()

    def test_half_english_and_half_hebrew(self) -> None:
        rows = self._rows()
        english = [r for r in rows if r["language"] == "en"]
        hebrew = [r for r in rows if r["language"] == "he"]
        assert len(english) == len(hebrew)
        assert len(english) + len(hebrew) == len(rows)

    def test_each_language_has_claims_and_look_alikes(self) -> None:
        rows = self._rows()
        for language in ("en", "he"):
            mine = [r["expected"] for r in rows if r["language"] == language]
            assert mine.count(C.EXPECT_CLAIMS) >= 12
            assert mine.count(C.EXPECT_CLEAR) >= 12

    def test_every_row_builds_a_request(self) -> None:
        for row in self._rows():
            body = C.request_body(row["reply"])
            assert json.dumps(row["reply"], ensure_ascii=False) in body["state"]


def test_the_measurement_script_asks_each_row_through_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The script imports the check's own request builder; here its decider is a fake."""
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "measure-reply-claims.py"
    spec = importlib.util.spec_from_file_location("measure_reply_claims", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fake = Decider(0.95)
    monkeypatch.setattr(module, "DeciderClient", lambda *args, **kwargs: fake)
    out = tmp_path / "result.json"
    assert module.main(["--json", str(out)]) == 0
    result = json.loads(out.read_text())
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))["sentences"]
    assert result["totals"]["n"] == len(rows)
    assert len(fake.requests) == len(rows)
    assert result["totals"]["threshold"] == C.CLAIM_THRESHOLD
    assert result["rows"][0]["probability"] == 0.95
    assert "MISS" in capsys.readouterr().out  # a decider that always says yes misses clears


# ── declared codes ───────────────────────────────────────────────────────────────────


class TestDeclaredCodes:
    def test_the_explain_root_names_every_code(self) -> None:
        from embodiment.explain.catalog import ENTRIES

        missing = [code for code in C.CODES if f"`{code}`" not in ENTRIES[()]]
        assert missing == []

    def test_the_status_entry_names_the_block_and_the_switch(self) -> None:
        from embodiment.explain.catalog import ENTRIES

        assert "`run_claims`" in ENTRIES[("status",)]
        assert C.ENV_RUN_CLAIM_CHECK in ENTRIES[("status",)]

    def test_every_record_passes_a_declared_constant(self) -> None:
        import ast

        tree = ast.parse(PackageSources("runs/claims").read_text(encoding="utf-8"))
        literal = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and "record" in node.func.attr
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ]
        assert literal == []
