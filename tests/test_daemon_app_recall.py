"""Recall reaching the prompt, missed asks, degrade hooks."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.daemon.app import entry as app_entry
from embodiment.memory import RoomMemory, SemanticRecall
from tests import _daemon_app_support as _support
from tests._daemon_app_support import _RecordingServer, make_complete
from tests._daemon_app_support_fakes import SPEECH, FakeEndpoint

harness = _support.harness


class TestRecallReachesThePrompt:
    """Round 7: Gwen was told where a key was, and could not say after a restart.

    ``status()["recall"]`` said ``mode: lexical, calls: 1`` and no
    degradation — which is exactly what a recall that found nothing because
    there was nothing to find would say. These drive the real store and
    assert on what actually reached the prompt.
    """

    ASK = "המפתח נמצא במגירה הכחולה"
    QUESTION = "איפה נמצא המפתח?"
    SUMMARIES = (
        "המשתמש פנה בברכת שלום וסיפק מידע לגבי מיקום של מפתח במגירה כחולה.",
        "המשתמש ציין את מיקום המפתח, והצד השני ביקש פירוט מדויק יותר.",
    )

    def _stocked_store(self, tmp_path: Path) -> Path:
        """The shape of the live store: one ask record and two summaries."""
        data_dir = tmp_path / "store"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        memory.remember(self.ASK, visibility="private", record_type="explicit-ask", deadline=5.0)
        for summary in self.SUMMARIES:
            memory.remember(
                summary, visibility="private", record_type="session-summary", deadline=5.0
            )
        memory.close(deadline=2.0)  # the restart between writing and asking
        return data_dir

    def test_the_prompt_carries_the_record_after_a_restart(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """The live miss, reproduced end to end: ask, restart, then ask about it."""
        data_dir = self._stocked_store(tmp_path)
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        complete = make_complete()
        h = harness(memory=memory, complete=complete)
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn(self.QUESTION)

        prompts = [m[0]["content"] for m in complete.seen if m and m[0]["role"] == "system"]
        assert prompts, "no system prompt reached the model"
        assert "מגירה" in prompts[-1], "the record never reached the prompt"
        assert "כחול" in prompts[-1]

        recall = h.app.status()["recall"]
        assert recall["last_hits"] >= 1
        assert recall["rendered_total"] >= 1
        assert recall["hits_total"] >= 1
        assert recall["empty_total"] == 0

    def test_the_recall_counters_can_show_a_zero(self, harness: Any, tmp_path: Path) -> None:
        """The counters have to be able to FAIL, or they prove nothing."""
        data_dir = tmp_path / "empty-store"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(memory=memory)
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn(self.QUESTION)

        recall = h.app.status()["recall"]
        assert recall["last_hits"] == 0
        assert recall["rendered_total"] == 0
        assert recall["empty_total"] == 1
        states = [e for e in h.events("state") if e.data.get("component") == "recall"]
        assert len(states) == 1
        assert states[0].data["status"] == "empty"

    def test_every_turn_publishes_its_recall_counts(self, harness: Any, tmp_path: Path) -> None:
        data_dir = self._stocked_store(tmp_path)
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(memory=memory)
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn(self.QUESTION)

        states = [e for e in h.events("state") if e.data.get("component") == "recall"]
        assert len(states) == 1
        data = states[0].data
        assert data["status"] == "searched"
        assert data["last_hits"] >= 1
        assert data["rendered"] >= 1
        blob = json.dumps(data, ensure_ascii=False)
        assert "מגירה" not in blob, "a recall event carried text"
        assert "מפתח" not in blob

    def test_the_blind_index_is_named_never_silent(self, harness: Any, tmp_path: Path) -> None:
        """The cause: a keyword search whose tokeniser cannot see the script."""
        data_dir = self._stocked_store(tmp_path)
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(memory=memory)
        h.app.attach_ear("host", FakeEndpoint())

        h.app.run_turn(self.QUESTION)

        assert app_module.APP_RECALL_LEXICAL_BLIND in h.ledger_codes()
        assert h.app.status()["recall"]["lexical_fallback_hits"] == 1

    def test_the_upstream_tokeniser_is_why(self) -> None:
        """Pinned against eidetic itself, so this diagnosis cannot rot quietly.

        If a later eidetic tokenises Hebrew, this fails and the workaround —
        and its degradation record — can be removed.
        """
        from eidetic.memory.scoring import _kw_tokenize

        assert _kw_tokenize("the key is in the blue drawer")
        assert _kw_tokenize("המפתח נמצא במגירה הכחולה") == []

    def test_an_ascii_question_needs_no_fallback(self, harness: Any, tmp_path: Path) -> None:
        data_dir = tmp_path / "latin-store"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        memory.remember("the key is in the blue drawer", visibility="private", deadline=5.0)
        h = harness(memory=memory)
        h.app.attach_ear("host", FakeEndpoint())

        h.app.run_turn("where is the key?")

        assert app_module.APP_RECALL_LEXICAL_BLIND not in h.ledger_codes()
        assert h.app.status()["recall"]["last_hits"] >= 1

    def test_a_recall_deadline_is_counted_as_its_own_thing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        def slow_recall(query: str, **kwargs: Any) -> Any:
            time.sleep(1.0)
            return SimpleNamespace(ok=True, records=[], degradation=None)

        h = harness(
            recall_fn=slow_recall,
            config=AppConfig(recall_deadline=0.05, poll_interval_s=0.01),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)

        recall = h.app.status()["recall"]
        assert recall["deadline_exceeded"] >= 1
        assert recall["errors"] == 0

    def test_a_memory_that_raises_is_counted_as_an_error(self, harness: Any) -> None:
        class Exploding:
            store_permission_failures = 0
            store_symlinks_skipped = 0
            store_non_files_skipped = 0
            store_root_is_symlink = False
            pending = 0
            abandoned_dropped = 0
            scope = "gwen"
            data_dir = "/dev/null"
            last_recall_mode = None

            def recall(self, *args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("no store")

            def remember(self, *args: Any, **kwargs: Any) -> Any:
                return SimpleNamespace(ok=False, record_id=None, degradation=None)

            def close(self, deadline: float = 1.0) -> Any:
                return SimpleNamespace(degradations=(), unconfirmed=())

        h = harness(memory=Exploding())
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)

        recall = h.app.status()["recall"]
        assert recall["errors"] >= 1
        assert app_module.APP_RECALL_FAILED in h.ledger_codes()


# ── a missed ask never puts the transcript in a record (post-wave review) ─────


class TestMissedAskCarriesNoSpeech:
    """``_note_missed_ask(text)`` is called with the raw user transcript. It
    may count and publish a ``state`` event; the text itself must never reach
    the ledger, the operational log, ``status()`` or any non-speech event
    (Q1: no speech in a record).
    """

    def test_the_marker_in_a_missed_ask_reaches_no_record(
        self, harness: Any, tmp_path: Path
    ) -> None:
        marker = "MARKERMISSED4242"
        # Carries an ask stem (so the heuristic fires) but matches no pattern
        # the detector knows, so Session.add_user returns None.
        utterance = f"I might remember {marker} someday"
        memory = RoomMemory(
            tmp_path / "store",
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(memory=memory)
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn(utterance)

        assert h.app.status()["memory"]["ask_not_detected"] == 1, "the heuristic did not fire"
        blob = json.dumps([r.to_dict() for r in h.state.ledger.read_all()], ensure_ascii=False)
        assert marker not in blob
        assert marker not in json.dumps(h.app.status(), ensure_ascii=False)
        assert marker not in (Path(h.state.dir) / "embodiment.log").read_text(encoding="utf-8")
        non_speech = [e.to_dict() for e in h.events() if e.kind not in ("transcript", "reply")]
        assert marker not in json.dumps(non_speech, ensure_ascii=False)
        states = [e.data for e in h.events("state") if e.data.get("status") == "ask-not-detected"]
        assert states
        assert states[-1]["ask_not_detected"] == 1


# ── on_degrade is wired (review finding 14) ───────────────────────────────────


class TestDegradeHooksAreWired:
    """``RealtimeEars`` and ``DashboardServer`` were built without their
    ``on_degrade`` hooks, so the client's SESSION_DROPPED / AUDIO_DROPPED /
    NOT_CONNECTED and the server's refusals never reached the ledger.
    """

    def test_a_client_degradation_reaches_the_ledger_once_per_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.realtime import client as client_module

        built: list[Any] = []

        class RecordingEars:
            def __init__(self, config: Any = None, *, on_degrade: Any = None) -> None:
                self.config = config
                self.on_degrade = on_degrade
                built.append(self)

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setattr(app_entry, "RealtimeEars", RecordingEars)
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)

        application = app_module.main()
        try:
            application._ears_factory(16000)
            assert built, "the client has no hook"
            assert built[0].on_degrade is not None, "the client has no hook"
            record = client_module.RealtimeDegradation(
                code=client_module.SESSION_DROPPED, reason="session ended without a local close"
            )
            built[0].on_degrade(record)
            built[0].on_degrade(record)
            codes = [r.code for r in application._state.ledger.read_all()]
            assert codes.count(client_module.SESSION_DROPPED) == 1, codes
            assert application.status()["degradations"][client_module.SESSION_DROPPED] == 2
        finally:
            application.close(deadline=2.0)

    def test_a_server_refusal_reaches_the_ledger(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)

        application = app_module.main()
        try:
            hook = _RecordingServer.captured.get("on_degrade")
            assert hook is not None, "the server has no hook"
            hook("http-refused-origin", "the Origin header is not on the allow-list")
            codes = [r.code for r in application._state.ledger.read_all()]
            assert "http-refused-origin" in codes
        finally:
            application.close(deadline=2.0)

    def test_a_hook_that_is_handed_garbage_never_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)
        application = app_module.main()
        try:
            hook = _RecordingServer.captured.get("on_degrade")
            assert hook is not None
            hook(None, object())
            hook("", "")
        finally:
            application.close(deadline=2.0)
