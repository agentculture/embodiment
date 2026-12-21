"""Turn instrumentation and the public hostname."""

from __future__ import annotations

import json
import re
import statistics
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment import turn as turn_module
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app.dx import seams as app_seams
from embodiment.memory import RoomMemory, SemanticRecall
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support import _RecordingServer, make_complete
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEndpoint

harness = _support.harness


class TestTurnInstrumentation:
    """t21's two criteria, which the record could not answer before.

    (1) median and p90 from end-of-speech to first reply audio, with the raw
    data behind them; (2) the id of the recalled record that reached the
    prompt. Numbers and ids only — never a word of what was said.
    """

    def _timed_harness(self, harness: Any, tmp_path: Path, **over: Any) -> Any:
        data_dir = tmp_path / "store"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        remembered = memory.remember(
            "המפתח נמצא במגירה הכחולה",
            visibility="private",
            record_type="explicit-ask",
            deadline=5.0,
        )
        return harness(memory=memory, **over), remembered.record_id

    def test_a_turn_records_monotone_stages_and_derived_milliseconds(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, _record_id = self._timed_harness(harness, tmp_path)
        h.app.start()
        h.clear()

        h.ears.emit(wire.SpeechStopped(item_id="i1", at_ms=1234))
        h.ears.emit(wire.TranscriptionCompleted(text="איפה נמצא המפתח?", item_id="i1"))
        deadline = time.monotonic() + 15.0
        while h.app.status()["turns"]["completed"] < 1:
            assert time.monotonic() < deadline, "no turn ran"
            time.sleep(0.02)
        time.sleep(0.2)

        recent = h.app.status()["turns"]["recent"]
        assert len(recent) == 1
        t = recent[0]

        # the stages, in order and all present
        for field_name in ("eos_at", "transcript_at", "reply_text_at", "first_audio_at"):
            assert t[field_name] is not None, field_name
        assert t["eos_at"] <= t["transcript_at"] <= t["reply_text_at"] <= t["first_audio_at"]
        assert t["spoken_done_at"] >= t["first_audio_at"]
        assert t["eos_wall"] is not None
        assert t["eos_at_ms"] == 1234, "lobes' own offset was not kept"

        # the derived figures, and that they agree with the raw data
        assert t["eos_to_first_audio_ms"] == pytest.approx(
            (t["first_audio_at"] - t["eos_at"]) * 1000.0, abs=0.01
        )
        assert t["transcript_to_first_audio_ms"] == pytest.approx(
            (t["first_audio_at"] - t["transcript_at"]) * 1000.0, abs=0.01
        )
        assert t["eos_to_first_audio_ms"] >= t["transcript_to_first_audio_ms"]
        assert t["superseded"] is False
        assert t["failed"] is False
        assert t["serial"] == 1

    def test_a_reader_can_compute_a_median_and_a_p90_from_status_alone(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, _record_id = self._timed_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        for _ in range(5):
            h.app.run_turn(SPEECH)

        recent = h.app.status()["turns"]["recent"]
        figures = [
            t["transcript_to_first_audio_ms"]
            for t in recent
            if t["transcript_to_first_audio_ms"] is not None
        ]
        assert len(figures) == 5
        assert statistics.median(figures) >= 0

    def test_the_recent_list_is_bounded(self, harness: Any, tmp_path: Path) -> None:
        h, _record_id = self._timed_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        for _ in range(app_module.RECENT_TURNS + 7):
            h.app.run_turn(SPEECH)

        recent = h.app.status()["turns"]["recent"]
        assert len(recent) == app_module.RECENT_TURNS
        assert recent[-1]["serial"] == app_module.RECENT_TURNS + 7, "newest last"

    def test_a_superseded_turn_has_no_audio_timing(self, harness: Any, tmp_path: Path) -> None:
        """None, not zero: that stage did not happen."""
        released = threading.Event()
        arrived = threading.Event()

        def slow(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            arrived.set()
            released.wait(timeout=10)
            return ModelResponse(content=REPLY)

        h, _record_id = self._timed_harness(harness, tmp_path, complete=slow)
        h.app.attach_ear("host", FakeEndpoint())
        thread = threading.Thread(target=lambda: h.app.run_turn(SPEECH), daemon=True)
        thread.start()
        assert arrived.wait(timeout=10)
        h.app._barge_in()
        released.set()
        thread.join(timeout=10)

        t = h.app.status()["turns"]["recent"][-1]
        assert t["superseded"] is True
        assert t["first_audio_at"] is None
        assert t["eos_to_first_audio_ms"] is None
        assert t["transcript_to_first_audio_ms"] is None
        assert t["reply_text_at"] is not None, "it did reach a reply"

    def test_a_turn_with_no_voice_has_no_audio_timing(self, harness: Any, tmp_path: Path) -> None:
        h, _record_id = self._timed_harness(harness, tmp_path)
        h.app.run_turn(SPEECH)  # no ear attached, so no voice
        t = h.app.status()["turns"]["recent"][-1]
        assert t["first_audio_at"] is None
        assert t["eos_to_first_audio_ms"] is None

    def test_the_rendered_record_ids_are_reported(self, harness: Any, tmp_path: Path) -> None:
        """(2): the id proves WHICH record answered, where a count cannot."""
        h, record_id = self._timed_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn("איפה נמצא המפתח?")

        t = h.app.status()["turns"]["recent"][-1]
        assert record_id in t["rendered_ids"]
        assert h.app.status()["recall"]["last_rendered_ids"] == t["rendered_ids"]
        spoken = [e for e in h.events("turn") if e.data.get("phase") == "spoken"]
        assert spoken
        assert record_id in spoken[-1].data["rendered_ids"]

    def test_a_turn_that_recalled_nothing_reports_no_ids(
        self, harness: Any, tmp_path: Path
    ) -> None:
        data_dir = tmp_path / "empty"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(memory=memory)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        assert h.app.status()["turns"]["recent"][-1]["rendered_ids"] == []

    def test_the_timings_reach_the_transcript_record_on_disk(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, record_id = self._timed_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn("איפה נמצא המפתח?")

        sessions = Path(h.state.dir) / "sessions"
        logs = [p for p in sessions.iterdir() if p.is_file()]
        assert logs
        records = [
            json.loads(line)
            for log in logs
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assistant = [r for r in records if r.get("role") == "assistant"]
        assert assistant, "no assistant record"
        turn_record = assistant[-1]
        assert turn_record["serial"] == 1
        assert turn_record["eos_to_first_audio_ms"] is None  # no eos in a direct call
        assert turn_record["transcript_to_first_audio_ms"] is not None
        assert record_id in turn_record["rendered_ids"]
        # the record is still a transcript record first
        assert turn_record["text"] == REPLY
        assert turn_record["role"] == "assistant"

    def test_a_failed_turn_is_marked_and_has_no_later_stages(
        self, harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hard to reach on purpose — the turn path guards nearly everything —
        so the fault is injected at the one call the guards wrap."""
        h, _record_id = self._timed_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())

        def exploding(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("the turn itself fell over")

        monkeypatch.setattr(app_seams, "run_one_turn", exploding)

        # t16: the reply runs inside BackgroundRecall, whose reply keeps the
        # never-silent rule — the fault is recorded and the fallback is spoken.
        assert h.app.run_turn(SPEECH).spoken == turn_module.FALLBACK_TEXT

        t = h.app.status()["turns"]["recent"][-1]
        assert t["failed"] is True
        assert t["reply_text_at"] is None, "no completion ever came back"
        assert "recall-events-complete-failed" in h.ledger_codes()
        assert h.app.status()["turns"]["failed"] == 1

    def test_no_word_of_what_was_said_enters_a_timing(self, harness: Any, tmp_path: Path) -> None:
        """The marker scan, extended to the new fields."""
        marker = "MARKERCANARY7788"
        h, _record_id = self._timed_harness(
            harness, tmp_path, complete=make_complete(f"reply {marker}")
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn(f"user said {marker}")

        recent = h.app.status()["turns"]["recent"]
        assert marker not in json.dumps(recent, ensure_ascii=False)
        assert marker not in json.dumps(
            h.app.status()["recall"]["last_rendered_ids"], ensure_ascii=False
        )
        spoken = [e for e in h.events("turn") if e.data.get("phase") == "spoken"]
        assert spoken
        assert marker not in json.dumps(spoken[-1].data, ensure_ascii=False)
        # every value in a timing is a number, a bool, or a charset-safe id
        for entry in recent:
            for key, value in entry.items():
                if key == "rendered_ids":
                    assert all(re.fullmatch(r"[A-Za-z0-9._-]+", i) for i in value), value
                else:
                    assert value is None or isinstance(value, (int, float, bool)), key


# ── the public hostname reaches the guard (review finding 3) ──────────────────


class TestPublicHostname:
    """``GuardConfig.public_hostname`` had no env or flag, so the documented
    "refuse a public Host until the RS256 verifier exists" path was dead code
    and the README overclaimed it. Now it is configured, and only then applies.
    """

    HOSTNAME = "gwen.example.com"

    def _guard_from_main(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)
        application = app_module.main()
        return application, _RecordingServer.captured["guard"]

    def test_a_request_for_the_public_host_is_refused_by_the_missing_verifier(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.http import guard as guard_module

        monkeypatch.setenv(app_module.ENV_PUBLIC_HOSTNAME, self.HOSTNAME)
        application, guard = self._guard_from_main(tmp_path, monkeypatch)
        try:
            assert guard.public_hostname == self.HOSTNAME
            secret = guard.config.install_secret
            headers = {
                "host": self.HOSTNAME,
                "origin": f"https://{self.HOSTNAME}",
                "authorization": f"Bearer {secret}",
                guard_module.ACCESS_ASSERTION_HEADER: "not-a-real-jwt",
            }
            decision = guard.check("POST", "/api/control/mute", headers)
            assert decision.allowed is False
            assert decision.code == guard_module.ACCESS_VERIFIER_MISSING_CODE, decision.to_dict()

            without = dict(headers)
            del without[guard_module.ACCESS_ASSERTION_HEADER]
            decision = guard.check("POST", "/api/control/mute", without)
            assert decision.allowed is False
            assert decision.code == guard_module.REFUSED_ACCESS_MISSING_CODE
        finally:
            application.close(deadline=2.0)

    def test_loopback_is_never_asked_for_an_assertion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(app_module.ENV_PUBLIC_HOSTNAME, self.HOSTNAME)
        application, guard = self._guard_from_main(tmp_path, monkeypatch)
        try:
            secret = guard.config.install_secret
            decision = guard.check(
                "POST",
                "/api/control/mute",
                {
                    "host": "127.0.0.1:8823",
                    "origin": "http://127.0.0.1:8823",
                    "authorization": f"Bearer {secret}",
                },
            )
            assert decision.allowed is True, decision.to_dict()
        finally:
            application.close(deadline=2.0)

    def test_unset_means_no_host_is_public(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(app_module.ENV_PUBLIC_HOSTNAME, raising=False)
        application, guard = self._guard_from_main(tmp_path, monkeypatch)
        try:
            assert guard.public_hostname == ""
            assert application._config.public_hostname is None
            assert application.status()["http"]["public_hostname_configured"] is False
        finally:
            application.close(deadline=2.0)

    def test_status_says_it_is_configured_without_naming_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(app_module.ENV_PUBLIC_HOSTNAME, self.HOSTNAME)
        application, _guard = self._guard_from_main(tmp_path, monkeypatch)
        try:
            status = application.status()
            assert status["http"]["public_hostname_configured"] is True
            assert self.HOSTNAME not in json.dumps(status), "the hostname leaked into status"
        finally:
            application.close(deadline=2.0)

    def test_the_start_verb_hands_the_hostname_to_the_child(self) -> None:
        from embodiment.cli import _build_parser
        from embodiment.cli._commands import start as start_cmd

        args = _build_parser().parse_args(["start", "--public-hostname", self.HOSTNAME])
        env = start_cmd._http_env(args)
        assert env[app_module.ENV_PUBLIC_HOSTNAME] == self.HOSTNAME

        plain = _build_parser().parse_args(["start"])
        assert app_module.ENV_PUBLIC_HOSTNAME not in start_cmd._http_env(plain)
