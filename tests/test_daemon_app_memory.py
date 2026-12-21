"""The memory lane, status, and the D5 fallback under semantic recall."""

from __future__ import annotations

import json
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.memory import RoomMemory, SemanticRecall
from tests import _daemon_app_support as _support
from tests._daemon_app_support import _t16_harness
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEndpoint
from tests._daemon_app_support_text import FakeSemanticMemory

harness = _support.harness


class TestTheMemoryLane:
    """The explicit-ask path, end to end, through the REAL session and store.

    Live, the operator asked Gwen to remember something and she said she
    would. The first run stored nothing and the second stored one record, and
    nothing in ``status()`` could show which had happened. These drive the
    real :class:`~embodiment.session.Session`, the real
    :class:`~embodiment.memory.RoomMemory` and the real files store.
    """

    def _real_memory_harness(self, harness: Any, tmp_path: Path, **over: Any) -> Any:
        """A harness whose memory is a real RoomMemory on a real private store."""
        data_dir = tmp_path / f"store{len(list(tmp_path.glob('store*')))}"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        return harness(memory=memory, **over), data_dir

    def test_a_spoken_ask_lands_a_record_in_the_private_store(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, data_dir = self._real_memory_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())

        assert h.app.submit_transcript("תזכרי שהחלב נגמר") is True
        h.app.run_turn("תזכרי שהחלב נגמר")

        files = [p for p in data_dir.rglob("*") if p.is_file()]
        assert files, f"nothing was written under {data_dir}"
        record = files[0]
        assert record.stat().st_size > 0
        assert stat.S_IMODE(record.stat().st_mode) == 0o600, oct(record.stat().st_mode)
        assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700

        memory_status = h.app.status()["memory"]
        assert memory_status["asks_detected"] == 1
        assert memory_status["remembered"] == 1
        assert memory_status["remember_failed"] == 0

    @pytest.mark.parametrize(
        "phrase",
        [
            "תזכרי שהחלב נגמר",
            "גוון, תזכרי שהחלב נגמר",
            "תזכרי, שהחלב נגמר",
        ],
    )
    def test_every_phrasing_the_operator_used_is_remembered(
        self, harness: Any, tmp_path: Path, phrase: str
    ) -> None:
        h, data_dir = self._real_memory_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(phrase)
        assert [p for p in data_dir.rglob("*") if p.is_file()], phrase
        assert h.app.status()["memory"]["remembered"] == 1, phrase

    def test_an_ordinary_utterance_writes_nothing_and_counts_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h, data_dir = self._real_memory_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn("מה שלומך היום")
        memory_status = h.app.status()["memory"]
        assert memory_status["asks_detected"] == 0
        assert memory_status["ask_not_detected"] == 0, "an ordinary sentence is not a miss"

    def test_an_ask_the_detector_misses_is_visible(self, harness: Any) -> None:
        """Item 4: a spoken ask that matches no pattern must never be silent."""
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()
        h.app.run_turn("אני רוצה שתזכרי את מה שאמרתי")

        assert h.app.status()["memory"]["ask_not_detected"] == 1
        states = [e for e in h.events("state") if e.data.get("status") == "ask-not-detected"]
        assert len(states) == 1
        assert states[0].data["component"] == "memory"
        assert h.app.status()["memory"]["asks_detected"] == 0

    def test_an_ask_during_a_barge_in_still_reaches_the_store(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Item 4's other candidate: was the ask lost because the turn was cut?

        It is not: the ask is written by ``add_user`` at INTAKE, before senses
        is ever called, so superseding the reply cannot lose the record. Gwen
        does not get to say "I'll remember" and then not remember because she
        was interrupted.
        """
        arrived = threading.Event()
        released = threading.Event()

        def slow_senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            arrived.set()
            released.wait(timeout=10)
            return ModelResponse(content=REPLY)

        h, data_dir = self._real_memory_harness(harness, tmp_path, complete=slow_senses)
        h.app.attach_ear("host", FakeEndpoint())

        thread = threading.Thread(target=lambda: h.app.run_turn("תזכרי שהחלב נגמר"), daemon=True)
        thread.start()
        assert arrived.wait(timeout=10)
        h.app._barge_in()
        released.set()
        thread.join(timeout=10)

        assert [p for p in data_dir.rglob("*") if p.is_file()], "the ask was lost to a barge-in"
        status = h.app.status()
        assert status["memory"]["remembered"] == 1
        assert status["turns"]["superseded"] == 1

    def test_a_session_writes_a_transcript_log(self, harness: Any, tmp_path: Path) -> None:
        """Item 3: the per-session log the live runs never created."""
        h, _data_dir = self._real_memory_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)

        sessions_dir = Path(h.state.dir) / "sessions"
        assert sessions_dir.is_dir(), "no per-session transcript directory"
        assert stat.S_IMODE(sessions_dir.stat().st_mode) == 0o700
        logs = [p for p in sessions_dir.iterdir() if p.is_file()]
        assert logs, "no transcript log was written"
        assert stat.S_IMODE(logs[0].stat().st_mode) == 0o600
        assert logs[0].stat().st_size > 0

        transcript_status = h.app.status()["session"]["transcript"]
        assert transcript_status is not None
        assert transcript_status["persistent"] is True
        assert transcript_status["max_bytes"] > 0

    def test_the_summary_is_attempted_and_written_at_close(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Item 2: no summary record survived either live run."""
        summaries: list[list[dict[str, Any]]] = []

        def summarise(messages: list[dict[str, Any]]) -> str:
            summaries.append(messages)
            return "דיברו על החלב."

        h, data_dir = self._real_memory_harness(harness, tmp_path, summarise=summarise)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        before = len([p for p in data_dir.rglob("*") if p.is_file()])

        h.app.close(deadline=4.0)

        assert summaries, "the summariser was never called"
        memory_status = h.app.status()["memory"]
        assert memory_status["summary_attempted"] == 1
        assert memory_status["summary_written"] == 1
        assert memory_status["summary_skip_reason"] is None
        after = len([p for p in data_dir.rglob("*") if p.is_file()])
        assert after >= before

    def test_a_missing_summariser_is_NAMED_not_merely_absent(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """What the live daemon did, and why nothing could see it."""
        h, _data_dir = self._real_memory_harness(harness, tmp_path)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        h.app.close(deadline=4.0)

        memory_status = h.app.status()["memory"]
        assert memory_status["summary_attempted"] == 1
        assert memory_status["summary_written"] == 0
        assert memory_status["summary_skip_reason"], "the absence was not named"

    def test_a_summariser_that_hangs_does_not_outlast_the_close(
        self, harness: Any, tmp_path: Path
    ) -> None:
        def hanging(messages: list[dict[str, Any]]) -> str:
            time.sleep(30)
            return "never"

        h, _data_dir = self._real_memory_harness(harness, tmp_path, summarise=hanging)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)

        started = time.monotonic()
        h.app.close(deadline=2.0)
        assert time.monotonic() - started < 8.0
        memory_status = h.app.status()["memory"]
        assert memory_status["summary_written"] == 0
        assert memory_status["summary_skip_reason"]

    def test_main_wires_a_summariser_at_all(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The live gap: Session.close writes nothing unless it is GIVEN one."""
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        application = app_module.main()
        try:
            assert application._summarise is not None
            assert callable(application._summarise)
        finally:
            application.close(deadline=2.0)


class TestStatus:
    def test_status_is_json_serialisable_and_never_raises(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        json.dumps(h.app.status(), ensure_ascii=False)

    def test_status_carries_every_store_counter(self, harness: Any) -> None:
        memory_status = harness().app.status()["memory"]
        for name in (
            "store_permission_failures",
            "store_symlinks_skipped",
            "store_non_files_skipped",
        ):
            assert memory_status[name] == 0, name
        assert memory_status["store_root_is_symlink"] is False

    def test_a_planted_store_symlink_is_reported_as_a_bool_not_a_count(self, harness: Any) -> None:
        """The flag is a bool; coercing it to an int would hide a tampered store."""

        class Tampered:
            store_permission_failures = 2
            store_symlinks_skipped = 1
            store_non_files_skipped = 3
            store_root_is_symlink = True
            pending = 0
            abandoned_dropped = 0
            scope = "gwen"
            data_dir = "/dev/null"
            last_recall_mode = None

            def close(self, deadline: float = 1.0) -> Any:
                return SimpleNamespace(degradations=(), unconfirmed=())

        memory_status = harness(memory=Tampered()).app.status()["memory"]
        assert memory_status["store_root_is_symlink"] is True
        assert memory_status["store_non_files_skipped"] == 3
        assert memory_status["store_permission_failures"] == 2

    def test_status_carries_the_browser_ear_contract(self, harness: Any) -> None:
        """t18 reads these two; v1 starts no RemoteEndpoint, so they are fixed."""
        status = harness().app.status()
        assert status["realtime_ear_enabled"] is False
        assert status["realtime_ws_url"] is None

    def test_the_browser_ear_fields_follow_the_config_when_one_is_set(self, harness: Any) -> None:
        h = harness(
            config=AppConfig(
                poll_interval_s=0.01,
                realtime_ear_enabled=True,
                realtime_ws_url="ws://127.0.0.1:8765",
            )
        )
        status = h.app.status()
        assert status["realtime_ear_enabled"] is True
        assert status["realtime_ws_url"] == "ws://127.0.0.1:8765"

    def test_ear_active_is_a_name_not_a_flag(self, harness: Any) -> None:
        """Confirmed for the coordinator's predicate: a string, never a bool."""
        h = harness()
        assert h.app.status()["ear"]["active"] is None
        h.app.attach_ear("host", FakeEndpoint())
        active = h.app.status()["ear"]["active"]
        assert isinstance(active, str)
        assert not isinstance(active, bool)
        assert active == "host"
        h.app.detach_ear()
        assert h.app.status()["ear"]["active"] is None

    def test_status_names_the_active_ear_and_the_client_count(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.app.attach_client()
        status = h.app.status()
        assert status["ear"]["active"] == "host"
        assert status["clients"]["count"] == 1

    def test_the_controls_bind_to_the_app(self, harness: Any) -> None:
        h = harness()
        controls = h.app.controls()
        started = controls.start_voice()
        assert started["ear"]
        assert controls.set_mute(True)["muted"] is True
        assert controls.status()["ear"]["active"]
        assert controls.stop_voice()["ear"] is None


class TestTheD5FallbackUnderSemanticRecall:
    """d5's exact-substring fallback exists because KEYWORD recall is blind to Hebrew.

    Semantic recall is not blind: zero hits there means nothing cleared the
    similarity threshold (c52), and an exact-substring rescue would render the
    very unrelated memories the threshold exists to keep out. So the fallback
    fires only when the recall that actually ran was lexical.
    """

    QUESTION = "איפה נמצא המפתח?"

    def test_a_semantic_recall_with_no_hits_does_not_fall_back(self, harness: Any) -> None:
        memory = FakeSemanticMemory([], mode="semantic", relevance=0.2)
        h = _t16_harness(harness, memory=memory)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(self.QUESTION)
        assert [mode for _, mode in memory.calls] == ["semantic"]
        assert app_module.APP_RECALL_LEXICAL_BLIND not in h.ledger_codes()

    def test_a_recall_demoted_to_keyword_still_falls_back(self, harness: Any) -> None:
        memory = FakeSemanticMemory([], mode="lexical", relevance=None)
        h = _t16_harness(harness, memory=memory)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(self.QUESTION)
        assert [mode for _, mode in memory.calls][:2] == ["semantic", "exact"]
        assert app_module.APP_RECALL_LEXICAL_BLIND in h.ledger_codes()

    def test_semantic_is_the_default_and_keyword_the_one_flag_rollback(self) -> None:
        assert AppConfig().recall_mode == "semantic"
        assert set(app_module.RECALL_MODES) == {"semantic", "keyword"}
