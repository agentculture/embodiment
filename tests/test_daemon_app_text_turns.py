"""Text turns, first part."""

from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.daemon.app.dx import dashboard as app_dashboard
from embodiment.http import server as server_module
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeTts, HeldSpawn, ScriptedComplete
from tests._daemon_app_support_text import POCKET_TEXT, _TextTurnsHelpers

harness = _support.harness


class TestTextTurns(_TextTurnsHelpers):
    """The chat page's three controls, bound to the daemon (t10 + t14)."""

    def test_a_typed_turn_answers_as_text_with_cited_sources_and_no_audio(
        self, harness: Any
    ) -> None:
        h, endpoint = self._build(harness)
        played_before = len(endpoint.played)
        h.clear()

        answer = h.app.controls().chat("מה עם הלוטרות?")

        assert answer["ok"] is True, answer
        assert answer["reply"] == REPLY
        assert isinstance(answer["turn_serial"], int)
        pocket, news = answer["sources"]
        assert pocket["source"] == "pocket"
        assert pocket["start"] == 65, "a recording's timestamp is seconds for the page"
        assert pocket["title"] == "synthetic standup"
        assert pocket["date"] == "2026-09-30"
        assert pocket["text"] == POCKET_TEXT
        assert news["source"] == "newspaper"
        assert news["start"] is None
        assert news["end"] is None
        assert news["date"] == "2026-10-01"
        assert news["link"] == "https://example.invalid/bridge"
        assert len(endpoint.played) == played_before, "a typed turn reached the speaker"
        # The typed answer is never a turn_serial'd reply event (the page has it already).
        assert all("turn_serial" not in e.data for e in h.events("reply"))

    def test_a_typed_turn_joins_the_session(self, harness: Any) -> None:
        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        roles = [m["role"] for m in h.app._session.messages()]
        assert roles[-2:] == ["user", "assistant"]

    def test_a_late_typed_recall_arrives_on_the_stream_never_the_speaker(
        self, harness: Any
    ) -> None:
        held = HeldSpawn()
        h, endpoint = self._build(
            harness,
            complete=ScriptedComplete(REPLY, "ועוד מהזיכרון."),
            lanes=app_module.AppLanes(recall_spawn=held, tts=FakeTts()),
            config=AppConfig(
                poll_interval_s=0.01, follow_up_threshold=0.5, follow_up_window_s=30.0
            ),
        )
        played = len(endpoint.played)
        answer = h.app.controls().chat("מה עם הלוטרות?")
        assert answer["ok"] is True
        assert answer["sources"] == []
        h.clear()

        held.land()

        follow = [e.data for e in h.events("reply")]
        assert len(follow) == 1, follow
        assert follow[0]["turn_serial"] == answer["turn_serial"]
        assert follow[0]["text"] == "ועוד מהזיכרון."
        assert follow[0]["sources"][0]["source"] == "pocket"
        assert len(endpoint.played) == played, "a typed follow-up reached the speaker"
        assert h.app.status()["recall_events"]["text"]["arrivals"]["follow_up"] == 1

    def test_the_speak_control_returns_audio_and_plays_nothing(self, harness: Any) -> None:
        h, endpoint = self._build(harness)
        played = len(endpoint.played)
        spoken = h.app.controls().speak("שלום.")
        assert spoken["ok"] is True, spoken
        assert spoken["content_type"] == "audio/wav"
        assert spoken["audio"][:4] == b"RIFF"
        assert len(endpoint.played) == played

    def test_the_clip_control_transcribes_and_runs_a_typed_turn(self, harness: Any) -> None:
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(24000)
            handle.writeframes(b"\x00\x00" * 2400)
        h, endpoint = self._build(harness)
        played = len(endpoint.played)
        answer = h.app.controls().clip(buf.getvalue(), None)
        assert answer["ok"] is True, answer
        assert answer["transcript"] == "מה עם הלוטרות?"
        assert answer["reply"] == REPLY
        assert len(endpoint.played) == played

    def test_each_user_turn_records_how_it_arrived(self, harness: Any) -> None:
        """d7: typed, recorded and uploaded turns say so in the session log."""
        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        h.app.controls().clip(self._wav(), None, None, "recorded")
        h.app.controls().clip(self._wav(), None, None, "uploaded")
        h.app.controls().clip(self._wav(), None)
        h.app.controls().clip(self._wav(), None, None, "typed")  # not a clip word
        vias = [row.get("via") for row in self._logged(h) if row["role"] == "user"]
        assert vias == ["typed", "recorded", "uploaded", "clip", "clip"]

    def test_a_clip_is_kept_in_the_state_dir_and_its_turn_links_it(self, harness: Any) -> None:
        """d10: the daemon keeps every clip; the history read shows the link."""
        h, _ = self._build(harness)
        h.app.controls().clip(self._wav(), None, None, "recorded")
        (row,) = [r for r in self._logged(h) if r["role"] == "user"]
        kept = Path(h.state.dir) / "recordings" / row["recording"]["file"]
        assert kept.read_bytes() == self._wav()
        assert h.app.status()["recordings"]["saved"] == 1
        conversation = h.app._history().conversation(h.app._current_session_log().stem)
        assert conversation["turns"][0]["recording"]["sha256"] == row["recording"]["sha256"]

    def test_room_speech_is_kept_like_a_recording_and_linked_with_its_times(
        self, harness: Any
    ) -> None:
        """d11 + d12: an utterance is cut by stream time, kept, and linked from its turn."""
        h, _ = self._build(harness)
        h.app._tap.reset(16000)
        for _ in range(20):
            h.app._tap.feed(b"\x01\x00" * 1600)
        h.app._on_event(wire.SpeechStarted(item_id="u1", at_ms=200))
        h.app._on_event(wire.SpeechStopped(item_id="u1", at_ms=1200))
        h.app._on_event(wire.TranscriptionCompleted(item_id="u1", text=SPEECH))
        h.app._run_heard(h.app._turn_queue.get_nowait())
        (row,) = [r for r in self._logged(h) if r["role"] == "user"]
        assert row["via"] == "spoken"
        kept = Path(h.state.dir) / "recordings" / row["recording"]["file"]
        assert kept.read_bytes()[:4] == b"RIFF"
        assert [t["type"] for t in row["timestamps"]] == ["witnessed", "transcribed"]
        meta = json.loads(kept.with_suffix(".json").read_text())
        assert meta["via"] == "spoken"
        assert [t["type"] for t in meta["timestamps"]] == ["witnessed", "received"]

    def test_every_turn_carries_typed_timestamps(self, harness: Any) -> None:
        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        h.app.controls().clip(self._wav(), None, None, "recorded", 1792800000.0)
        rows = self._logged(h)
        kinds = [(r["role"], [t["type"] for t in r.get("timestamps", [])]) for r in rows]
        assert kinds == [
            ("user", ["received"]),
            ("assistant", ["generated"]),
            ("user", ["recorded", "received", "transcribed"]),
            ("assistant", ["generated"]),
        ]
        assert rows[2]["timestamps"][0] == {
            "type": "recorded",
            "at": "2026-10-24T00:00:00.000Z",
            "by": "client",
        }

    def test_new_conversation_ends_the_live_one_and_settles_it_at_once(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Operator, 2026-10-24: there was no "new conversation"."""
        from embodiment.daemon.history import SettledLedger

        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        first = h.app._session.session_id
        result = h.app.controls().new_conversation()
        assert result == {"started": True, "ended": first}
        assert h.app._session is None, "the next turn opens a new session"
        h.app.controls().chat("ועכשיו שאלה חדשה")
        assert h.app._session.session_id != first
        # settled now, not after 30 minutes of quiet
        assert h.app._settle_tick(SettledLedger(tmp_path / "s.json"), {}, time.time()) == 1
        (event,) = h.events("conversation")
        assert event.data["id"] == first
        assert h.app.status()["conversations"]["started_new"] == 1

    def test_new_conversation_waits_inside_the_control_deadline(self) -> None:
        """Review of PR #101: a wait past the HTTP deadline would answer 'failed' and
        then swap the session unseen."""
        assert app_module.NEW_CONVERSATION_WAIT_S < server_module.DEFAULT_CONTROL_TIMEOUT_S

    def test_a_busy_conversation_is_refused_and_nothing_ends(
        self, harness: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        first = h.app._session.session_id
        monkeypatch.setattr(app_dashboard, "NEW_CONVERSATION_WAIT_S", 0.05)
        results: list = []
        h.app._conversation.acquire()
        try:
            held = threading.Thread(
                target=lambda: results.append(h.app.controls().new_conversation())
            )
            held.start()
            held.join(5)
        finally:
            h.app._conversation.release()
        assert results == [{"started": False, "ended": None, "reason": "busy"}]
        assert h.app._session.session_id == first

    def test_an_ended_conversation_skips_the_quiet_period_only_once(
        self, harness: Any, tmp_path: Path
    ) -> None:
        from embodiment.daemon.history import SettledLedger

        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        first = h.app._session.session_id
        h.app.controls().new_conversation()
        ledger, announced = SettledLedger(tmp_path / "s.json"), {}
        assert h.app._settle_tick(ledger, announced, time.time()) == 1
        assert first not in h.app._ended_conversations, "pruned once announced"

    def test_close_waits_for_an_ended_conversations_summary(self, harness: Any) -> None:
        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        h.app.controls().new_conversation()
        h.app.close(deadline=5.0)
        assert all(not t.is_alive() for t in h.app._session_closers)
