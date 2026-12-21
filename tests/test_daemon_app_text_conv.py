"""Text turns, second part: the conversation controls."""

from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path
from typing import Any

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import SPEECH
from tests._daemon_app_support_text import _TextTurnsHelpers

harness = _support.harness


class TestTextTurns(_TextTurnsHelpers):
    """The chat page's three controls, bound to the daemon (t10 + t14)."""

    def test_new_conversation_with_nothing_said_ends_nothing(self, harness: Any) -> None:
        h, _ = self._build(harness)
        assert h.app.controls().new_conversation() == {"started": True, "ended": None}

    def test_the_prompt_says_when_the_conversation_last_spoke(self, harness: Any) -> None:
        h, _ = self._build(harness)
        assert app_module.SINCE_LINE_PREFIX not in h.app._clock_line()
        h.app.controls().chat("מה עם הלוטרות?")
        h.app._ensure_session().add_user("עוד שאלה")
        assert app_module.SINCE_LINE_PREFIX in h.app._clock_line()

    def test_a_spoken_turn_records_it_was_spoken(self, harness: Any) -> None:
        h, _ = self._build(harness)
        h.app.run_turn(SPEECH)
        vias = [row.get("via") for row in self._logged(h) if row["role"] == "user"]
        assert vias == ["spoken"]

    def test_a_quiet_conversation_is_announced_once_without_its_words(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """d7: one ``conversation`` event per settled state; never the text."""
        from embodiment.daemon.history import SETTLE_AFTER_S, SettledLedger

        h, _ = self._build(harness)
        h.app.controls().chat("מה עם הלוטרות?")
        ledger, announced = SettledLedger(tmp_path / "settled.json"), {}
        now = time.time()
        assert h.app._settle_tick(ledger, announced, now) == 0, "not quiet yet"
        assert h.app._settle_tick(ledger, announced, now + SETTLE_AFTER_S + 1) == 1
        assert h.app._settle_tick(ledger, announced, now + SETTLE_AFTER_S + 2) == 0
        (event,) = h.events("conversation")
        assert set(event.data) == {"id", "status", "last", "turns"}
        assert event.data["status"] == "settled"
        assert event.data["turns"] == 1
        assert "לוטרות" not in json.dumps(event.data, ensure_ascii=False)
        assert ledger.load() == {event.data["id"]: event.data["last"]}
        assert h.app.status()["conversations"]["settled_announced"] == 1

        h.app.controls().chat("ועוד שאלה")  # continued: it settles again later
        later = time.time() + SETTLE_AFTER_S + 1
        assert h.app._settle_tick(ledger, announced, later) == 1

    def test_a_refused_chat_carries_the_layers_code_and_status(self, harness: Any) -> None:
        h, _ = self._build(harness)
        answer = h.app.controls().chat("   ")
        assert answer["ok"] is False
        assert answer["http_status"] == 400
        assert answer["code"]

    def test_a_busy_conversation_is_a_retryable_503_that_writes_nothing(self, harness: Any) -> None:
        h, _ = self._build(harness, config=AppConfig(poll_interval_s=0.01, completion_deadline=0.2))
        first = h.app.controls().chat("FIRST-TYPED-MARKER")
        assert first["ok"] is True, first
        before = list(h.app._session.messages())
        release, holder = self._hold_the_conversation(h)
        try:
            started = time.monotonic()
            answer = h.app.controls().chat("BUSY-TYPED-MARKER")
            elapsed = time.monotonic() - started
        finally:
            release.set()
            holder.join(5)

        assert answer["ok"] is False
        assert answer["code"] == app_module.APP_TEXT_TURN_BUSY
        assert answer["http_status"] == 503
        assert answer["turn_serial"] is None
        assert elapsed < 2.0, f"the typed turn waited {elapsed:.2f}s past its bound"
        assert h.app._session.messages() == before, "a dangling user turn was left"
        logs = b"".join(
            p.read_bytes() for p in (Path(h.state.dir) / "sessions").iterdir() if p.is_file()
        )
        assert "FIRST-TYPED-MARKER".encode() in logs, "the log check would see nothing"
        assert "BUSY-TYPED-MARKER".encode() not in logs
        assert all("BUSY-TYPED-MARKER" not in str(e.data) for e in h.events("transcript"))
        codes = h.ledger_codes()
        assert app_module.APP_TEXT_TURN_BUSY in codes
        assert "text-turn-failed" not in codes
        assert h.app.status()["text_turns"]["busy"] == 1

    def test_the_busy_code_is_the_text_layers(self) -> None:
        from embodiment.daemon import text_turns

        assert text_turns.TEXT_TURN_BUSY == app_module.APP_TEXT_TURN_BUSY

    def test_the_typed_turn_takes_the_conversation_bounded_before_the_user_turn(
        self, harness: Any
    ) -> None:
        h, _ = self._build(harness, config=AppConfig(poll_interval_s=0.01, completion_deadline=0.2))
        h.app.controls().chat("warm up")
        log: list[Any] = []

        class RecordingLock:
            def __init__(self) -> None:
                self._inner = threading.RLock()

            def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
                log.append(("acquire", timeout))
                return self._inner.acquire(blocking, timeout)

            def release(self) -> None:
                log.append("release")
                self._inner.release()

            def __enter__(self) -> bool:
                return self.acquire()

            def __exit__(self, *exc: Any) -> None:
                self.release()

        h.app._conversation = RecordingLock()  # type: ignore[assignment]
        session = h.app._session
        real_add_user, real_add_assistant = session.add_user, session.add_assistant
        session.add_user = lambda text, metadata=None: (
            log.append("user"),
            real_add_user(text, metadata=metadata),
        )[1]
        session.add_assistant = lambda text, metadata=None: (
            log.append("assistant"),
            real_add_assistant(text, metadata=metadata),
        )[1]

        assert h.app.controls().chat("second")["ok"] is True
        first = log[0]
        assert first[0] == "acquire", log
        assert 0 < first[1] <= 0.2 + 1e-9, log
        assert log.index("user") > 0, log
        assert log[-1] == "release", log
        # Held without a gap from the first acquire to the last release: a voice
        # turn can never slip in between the user turn and the assistant turn.
        depth = 0
        for index, entry in enumerate(log):
            depth += -1 if entry == "release" else (1 if isinstance(entry, tuple) else 0)
            if index < len(log) - 1:
                assert depth >= 1, log
        assert depth == 0, log

    def test_a_clip_answers_with_its_turns_serial(self, harness: Any) -> None:
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(24000)
            handle.writeframes(b"\x00\x00" * 2400)
        h, _ = self._build(harness)
        chat = h.app.controls().chat("מה עם הלוטרות?")
        answer = h.app.controls().clip(buf.getvalue(), None)
        assert answer["ok"] is True, answer
        assert isinstance(answer["turn_serial"], int)
        assert answer["turn_serial"] == chat["turn_serial"] + 1
        assert answer["turn_ref"] != chat["turn_ref"]  # each turn its own reference (D5)
        assert len(answer["turn_ref"]) == 32
        refused = h.app.controls().clip(b"not audio", None)
        assert refused["ok"] is False
        assert refused["turn_serial"] is None
        assert refused["turn_ref"] is None

    def test_status_reports_the_s2s_role_by_name_only(self, harness: Any) -> None:
        h, _ = self._build(harness, config=AppConfig(poll_interval_s=0.01, s2s_role="s2s"))
        assert h.app.status()["speech_to_speech"] == {"role": "s2s", "enabled": False}
        assert harness().app.status()["speech_to_speech"] == {"role": None, "enabled": False}
