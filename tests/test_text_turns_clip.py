"""Part of the tests in ``test_text_turns.py``: clip and http."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import embodiment.daemon.text_turns as T
from embodiment.daemon.text_turns import TextTurnsConfig
from embodiment.daemon.text_turns import service as text_turns_service
from tests._text_turns_support import (
    PCM,
    FakeSession,
    Gate,
    LoggingSession,
    _Opener,
    _wav,
    make,
    make_wav,
)


class TestHttpTranscribe:
    def test_multipart_shape_and_text(self):
        op = _Opener(json.dumps({"text": "שלום"}).encode())
        cfg = TextTurnsConfig(gateway_url="http://gw:1/", api_key="k", stt_model="stt")
        out = T.http_transcribe(b"AUDIO", "clip.wav", "audio/wav", cfg, opener=op)
        req, timeout = op.requests[0]
        assert out == "שלום"
        assert timeout == cfg.stt_deadline
        assert req.full_url == "http://gw:1/v1/audio/transcriptions"
        assert req.get_header("Authorization") == "Bearer k"
        assert req.get_header("Content-type").startswith("multipart/form-data; boundary=")
        assert b'filename="clip.wav"' in req.data
        assert b"AUDIO" in req.data
        assert b'name="model"' in req.data
        assert b'name="language"' in req.data

    def test_bad_scheme_and_bad_body_raise(self):
        ftp, cfg, bad_body = (
            TextTurnsConfig(gateway_url="ftp://x"),
            TextTurnsConfig(),
            _Opener(b'{"nope":1}'),
        )
        with pytest.raises(ValueError):
            T.http_transcribe(b"a", "c.wav", "audio/wav", ftp)
        with pytest.raises(ValueError):
            T.http_transcribe(b"a", "c.wav", "audio/wav", cfg, opener=bad_body)

    def test_oversize_response_raises(self):
        body = b"x" * (T.MAX_TRANSCRIPT_BYTES + 10)
        cfg, opener = TextTurnsConfig(), _Opener(body)
        with pytest.raises(ValueError):
            T.http_transcribe(b"a", "c.wav", "audio/wav", cfg, opener=opener)

    def test_default_stt_used_when_not_injected(self, monkeypatch):
        monkeypatch.setattr(text_turns_service, "http_transcribe", lambda *a, **k: "via-default")
        tt, _ = make()
        assert tt.handle_clip(make_wav(0.5)).transcript == "via-default"

    def test_key_not_in_repr(self):
        assert "secret" not in repr(TextTurnsConfig(api_key="secret"))


class TestTheClipClocksAreMeasured:
    """t23: the clip cap and the stt clock, from the measurement (lapse l3)."""

    def test_a_clip_is_at_most_a_minute(self):
        assert T.MAX_CLIP_SECONDS == 60.0
        assert TextTurnsConfig().max_clip_seconds == 60.0

    def test_the_stt_factor_is_the_measured_max_not_an_assumption(self):
        # docs/live-test-results/2026-10-23-recall-gemma2.md, lapse l3: seconds of
        # transcription per second of audio, median 0.314, p90 0.497, max 0.614 (n=28).
        assert T.STT_SECONDS_PER_AUDIO_SECOND == 0.614
        assert not hasattr(T, "_STT_ASSUMED_REALTIME_FACTOR")
        assert T.STT_DEADLINE_S == pytest.approx(10.0 + 60.0 * 0.614)
        assert TextTurnsConfig().stt_deadline == T.STT_DEADLINE_S

    def test_the_byte_cap_is_one_uncompressed_minute_and_no_more(self):
        # The heaviest uncompressed upload sized for: 48 kHz, 16-bit, stereo.
        minute = _wav(T.MAX_CLIP_SECONDS, rate=48000, channels=2)
        assert len(minute) <= T.MAX_CLIP_BYTES
        assert T.MAX_CLIP_BYTES < 12 * 1000 * 1000, "sized for 60 s, not the old 300 s"
        assert T.MAX_CLIP_BYTES - len(minute) <= 64 * 1024

    def test_a_full_minute_at_the_heaviest_rate_is_accepted(self):
        tt, _ = make(stt=lambda *a: "hi")
        assert tt.handle_clip(_wav(60.0, rate=48000, channels=2)).ok

    def test_a_minute_and_a_bit_is_refused_by_duration(self):
        called = []
        tt, _ = make(stt=lambda *a: called.append(a) or "x")
        r = tt.handle_clip(make_wav(61.0))
        assert r.http_status == 413
        assert r.code == T.REFUSED_CLIP_TOO_LONG
        assert not called

    def test_the_dashboard_recorder_stops_at_the_same_cap(self):
        source = (
            Path(__file__).resolve().parent.parent / "web/src/components/AudioControls.tsx"
        ).read_text(encoding="utf-8")
        assert f"MAX_CLIP_SECONDS = {int(T.MAX_CLIP_SECONDS)};" in source


class TestTheConversationIsHeldBeforeTheUserTurn:
    def test_the_gate_is_taken_before_add_user_and_released_after_add_assistant(self):
        log = []
        gate = Gate(log=log)
        tt, _ = make(
            session=LoggingSession(log),
            hold_conversation=gate.hold,
            release_conversation=gate.release,
        )
        assert tt.handle_text("hi").ok
        assert log == ["hold", "user", "assistant", "release"]

    def test_a_busy_conversation_is_a_503_with_no_user_turn_and_no_failure(self):
        session = FakeSession()
        ran = []
        gate = Gate(admit=False)
        tt, rec = make(
            session=session,
            run_text_turn=lambda t: ran.append(t) or "reply",
            hold_conversation=gate.hold,
            release_conversation=gate.release,
        )
        result = tt.handle_text("hi")
        assert not result.ok
        assert result.code == T.TEXT_TURN_BUSY == "app-text-turn-busy"
        assert result.http_status == 503
        assert session.calls == []
        assert ran == []
        assert gate.log == ["hold"], "released a conversation it never held"
        assert all(code != T.TEXT_TURN_FAILED for code, _ in rec)

    def test_the_gate_is_released_when_the_turn_raises(self):
        gate = Gate()

        def boom(text):
            raise RuntimeError("x")

        tt, _ = make(
            run_text_turn=boom, hold_conversation=gate.hold, release_conversation=gate.release
        )
        assert tt.handle_text("hi").code == T.TEXT_TURN_FAILED
        assert gate.log == ["hold", "release"]

    def test_a_raising_gate_degrades_never_raises(self):
        def hold():
            raise RuntimeError("lock")

        tt, rec = make(hold_conversation=hold, release_conversation=lambda: None)
        assert tt.handle_text("hi").code == T.TEXT_TURN_FAILED

    def test_a_busy_clip_keeps_its_transcript_and_the_busy_code(self):
        tt, _ = make(
            stt=lambda a, f, c: "words",
            hold_conversation=lambda: False,
            release_conversation=lambda: None,
        )
        result = tt.handle_clip(make_wav(1.0))
        assert result.code == T.TEXT_TURN_BUSY
        assert result.http_status == 503
        assert result.transcript == "words"


class TestSpeakHasTheTextCap:
    def test_an_over_long_message_is_refused_413_before_tts(self):
        calls = []
        tt, _ = make(tts=lambda s, c: calls.append(s) or PCM)
        result = tt.speak_message("a. " * (T.MAX_TEXT_CHARS // 3 + 1))
        assert not result.ok
        assert result.code == T.REFUSED_TEXT_TOO_LONG
        assert result.http_status == 413
        assert calls == []

    def test_a_message_at_the_cap_is_spoken(self):
        tt, _ = make(tts=lambda s, c: PCM)
        assert tt.speak_message("a" * T.MAX_TEXT_CHARS).ok


class TestAClipCarriesItsTurnSerial:
    def test_a_successful_clip_carries_the_serial_the_turn_reported(self):
        class Reply:
            spoken = "answer"
            turn_serial = 9

        tt, _ = make(stt=lambda a, f, c: "words", run_text_turn=lambda t: Reply())
        result = tt.handle_clip(make_wav(1.0))
        assert result.ok
        assert result.turn_serial == 9
        assert tt.handle_text("hi").turn_serial == 9

    def test_a_plain_string_reply_has_no_serial(self):
        tt, _ = make(stt=lambda a, f, c: "words")
        assert tt.handle_clip(make_wav(1.0)).turn_serial is None

    def test_a_refused_clip_carries_none(self):
        tt, _ = make(stt=lambda a, f, c: "words")
        assert tt.handle_clip(b"not audio at all").turn_serial is None
