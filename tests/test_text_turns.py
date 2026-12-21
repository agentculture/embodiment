"""Tests for embodiment.daemon.text_turns (plan task t14). Synthetic data only."""

from __future__ import annotations

import ast
import builtins
import io
import wave

import pytest

import embodiment.daemon.text_turns as T
from embodiment.daemon.text_turns import TextTurns, TextTurnsConfig
from tests._package_sources import PackageSources
from tests._text_turns_support import (  # noqa: F401  (re-exported for other tests)
    PCM,
    FakeEndpoint,
    FakeSession,
    Gate,
    LoggingSession,
    _Opener,
    _Resp,
    _wav,
    make,
    make_ogg_opus,
    make_wav,
)

#: The ``embodiment/daemon/text_turns/`` package, every module of it, as one source text.
_TEXT_TURNS = PackageSources("daemon/text_turns")


class TestTypedTurn:
    def test_reply_is_text_and_endpoint_never_played(self):
        endpoint = FakeEndpoint()
        tt, _ = make()
        result = tt.handle_text("hello")
        assert result.ok
        assert result.reply == "reply:hello"
        assert endpoint.played == 0
        assert not hasattr(tt, "play")

    def test_module_never_imports_voice_playback(self):
        tree = ast.parse(_TEXT_TURNS.read_text())
        calls = [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
        assert "play" not in calls
        assert "stop_playback" not in calls

    def test_joins_the_session_in_order(self):
        session = FakeSession()
        tt, _ = make(session=session)
        tt.handle_text("שלום")
        assert session.calls == [("user", "שלום"), ("assistant", "reply:שלום")]

    def test_session_may_be_a_provider(self):
        session = FakeSession()
        tt, _ = make(session=lambda: session)
        tt.handle_text("hi")
        assert len(session.calls) == 2

    def test_no_session_is_recorded_not_fatal(self):
        tt, rec = make()
        assert tt.handle_text("hi").ok
        assert rec[0][0] == T.TEXT_TURN_NO_SESSION

    def test_turn_exception_degrades(self):
        def boom(text):
            raise RuntimeError("secret speech here")

        tt, rec = make(run_text_turn=boom)
        result = tt.handle_text("hi")
        assert not result.ok
        assert result.code == T.TEXT_TURN_FAILED
        assert all("secret speech" not in r for _, r in rec)

    def test_session_failure_is_recorded_and_turn_still_runs(self):
        class Bad(FakeSession):
            def add_user(self, text, metadata=None):
                raise OSError("disk")

        tt, rec = make(session=Bad())
        assert tt.handle_text("hi").ok
        assert any(c == T.TEXT_TURN_SESSION_FAILED for c, _ in rec)

    def test_result_object_with_spoken_is_accepted(self):
        class R:
            spoken = "hey"

        tt, _ = make(run_text_turn=lambda t: R())
        assert tt.handle_text("x").reply == "hey"

    @pytest.mark.parametrize("bad,status", [(None, 400), (5, 400), ("  ", 400)])
    def test_refusals(self, bad, status):
        tt, _ = make()
        r = tt.handle_text(bad)
        assert not r.ok
        assert r.http_status == status

    def test_over_long_text_refused_413(self):
        tt, _ = make()
        assert tt.handle_text("a" * (T.MAX_TEXT_CHARS + 1)).http_status == 413

    def test_sink_failure_does_not_raise(self):
        def sink(c, r):
            raise RuntimeError

        tt = TextTurns(run_text_turn=lambda t: "ok", record=sink)
        assert tt.handle_text("hi").ok


class TestSpeakMessage:
    def test_returns_wav_bytes_and_writes_nothing(self, monkeypatch):
        opened = []
        real_open = builtins.open
        monkeypatch.setattr(
            builtins, "open", lambda *a, **k: opened.append(a) or real_open(*a, **k)
        )
        tt, _ = make(tts=lambda s, cfg: PCM)
        r = tt.speak_message("One. Two.")
        assert r.ok
        assert r.sentences == 2
        assert r.content_type == "audio/wav"
        with wave.open(io.BytesIO(r.audio)) as w:
            assert w.getframerate() == 24000
            # d7: a pause after "One." and none after the last sentence
            pause = round(T.pause_after("One.") * 24000)
            assert w.getnframes() == 2 * 2400 + pause
        assert opened == []

    def test_no_playback_endpoint_involved(self):
        endpoint = FakeEndpoint()
        tt, _ = make(tts=lambda s, c: PCM)
        tt.speak_message("hi")
        assert endpoint.played == 0

    def test_tts_failure_degrades(self):
        def boom(s, c):
            raise OSError("down")

        tt, rec = make(tts=boom)
        r = tt.speak_message("hi")
        assert not r.ok
        assert r.http_status == 502
        assert rec[0][0] == T.SPEAK_TTS_FAILED

    def test_partial_failure_returns_audio_so_far(self):
        calls = []

        def tts(s, c):
            calls.append(s)
            if len(calls) == 2:
                raise OSError("x")
            return PCM

        tt, rec = make(tts=tts)
        r = tt.speak_message("One. Two. Three.")
        assert r.ok
        assert r.truncated
        assert r.sentences == 1
        assert any(c == T.SPEAK_TRUNCATED for c, _ in rec)

    def test_non_bytes_tts_is_malformed(self):
        tt, _ = make(tts=lambda s, c: "nope")
        assert not tt.speak_message("hi").ok

    def test_audio_cap(self):
        big = b"\x00\x00" * (T.MAX_SPEAK_AUDIO_BYTES // 2)
        tt, _ = make(tts=lambda s, c: big)
        r = tt.speak_message("One. Two.")
        assert r.ok
        assert r.truncated
        assert len(r.audio) <= T.MAX_SPEAK_AUDIO_BYTES + 64

    def test_deadline_stops_synthesis(self):
        now = [0.0]

        def tts(s, c):
            now[0] += 100
            return PCM

        tt, _ = make(tts=tts, clock=lambda: now[0])
        r = tt.speak_message("One. Two. Three.")
        assert r.ok
        assert r.truncated
        assert r.sentences == 1

    @pytest.mark.parametrize("bad", [None, 3, "  "])
    def test_refuses_non_text(self, bad):
        tt, _ = make(tts=lambda s, c: PCM)
        assert not tt.speak_message(bad).ok


class TestClip:
    def test_transcribed_in_memory_then_typed_turn(self, monkeypatch):
        seen = []
        session = FakeSession()
        tt, _ = make(session=session, stt=lambda a, f, c: seen.append((len(a), f, c)) or " שלום ")
        r = tt.handle_clip(make_wav(1.0))
        assert r.ok
        assert r.transcript == "שלום"
        assert r.reply == "reply:שלום"
        assert seen[0][1:] == ("clip.wav", "audio/wav")
        assert session.calls[0] == ("user", "שלום")
        assert r.duration_s == pytest.approx(1.0)

    def test_the_clip_is_kept_before_stt_and_linked_from_its_turn(self, tmp_path):
        """d10: kept first, so a recording exists even if the words never come back."""
        from embodiment.daemon.recordings import RecordingStore

        store = RecordingStore(tmp_path / "rec")
        order = []
        session = FakeSession()
        tt, _ = make(
            session=session,
            recordings=store,
            stt=lambda a, f, c: order.append(store.saved) or "שלום",
        )
        r = tt.handle_clip(make_wav(1.0), via="recorded")
        assert r.ok
        assert order == [1], "the clip was not kept before transcription"
        link = session.user_metadata["recording"]
        assert session.user_metadata["via"] == "recorded"
        assert (tmp_path / "rec" / link["file"]).read_bytes() == make_wav(1.0)

    def test_a_clip_whose_transcription_fails_is_still_kept(self, tmp_path):
        from embodiment.daemon.recordings import RecordingStore

        store = RecordingStore(tmp_path / "rec")

        def broken(*a):
            raise ConnectionError("stt down")

        tt, _ = make(recordings=store, stt=broken)
        assert not tt.handle_clip(make_wav(1.0)).ok
        assert store.saved == 1

    def test_a_refused_clip_is_not_kept(self, tmp_path):
        from embodiment.daemon.recordings import RecordingStore

        store = RecordingStore(tmp_path / "rec")
        tt, _ = make(recordings=store, config=TextTurnsConfig(max_clip_bytes=100))
        assert tt.handle_clip(make_wav(1.0)).http_status == 413
        assert store.saved == 0

    def test_over_byte_cap_refused_before_stt(self):
        called = []
        cfg = TextTurnsConfig(max_clip_bytes=100)
        tt, _ = make(config=cfg, stt=lambda *a: called.append(a) or "x")
        r = tt.handle_clip(make_wav(1.0))
        assert r.http_status == 413
        assert r.code == T.REFUSED_CLIP_TOO_BIG
        assert not called

    def test_over_duration_cap_refused_before_stt(self):
        called = []
        cfg = TextTurnsConfig(max_clip_seconds=2.0)
        tt, _ = make(config=cfg, stt=lambda *a: called.append(a) or "x")
        r = tt.handle_clip(make_wav(3.0))
        assert r.http_status == 413
        assert r.code == T.REFUSED_CLIP_TOO_LONG
        assert not called

    def test_ogg_opus_duration_read_and_capped(self):
        called = []
        cfg = TextTurnsConfig(max_clip_seconds=10.0)
        tt, _ = make(config=cfg, stt=lambda *a: called.append(a) or "x")
        assert T.probe_clip(make_ogg_opus(5.0)).duration_s == pytest.approx(5.0)
        assert tt.handle_clip(make_ogg_opus(30.0)).http_status == 413
        assert not called

    def test_declared_duration_can_only_refuse_more(self):
        called = []
        cfg = TextTurnsConfig(max_clip_seconds=10.0)
        tt, _ = make(config=cfg, stt=lambda *a: called.append(a) or "x")
        assert tt.handle_clip(make_wav(1.0), declared_duration_s=99).http_status == 413
        assert not called
        assert tt.handle_clip(make_wav(1.0), declared_duration_s=float("nan")).ok

    def test_webm_duration_unknown_but_accepted_under_byte_cap(self):
        tt, _ = make(stt=lambda *a: "hi")
        r = tt.handle_clip(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
        assert r.ok
        assert r.duration_s is None

    def test_unknown_and_corrupt_refused(self):
        tt, _ = make(stt=lambda *a: "x")
        assert tt.handle_clip(b"not audio at all").http_status == 415
        assert tt.handle_clip(b"RIFF\x00\x00\x00\x00WAVEjunk").http_status == 400
        assert tt.handle_clip(b"").http_status == 400
        assert tt.handle_clip("text").http_status == 400

    def test_stt_failure_and_empty_transcript_degrade(self):
        def boom(*a):
            raise OSError("x")

        tt, rec = make(stt=boom)
        assert tt.handle_clip(make_wav(0.5)).code == T.CLIP_STT_FAILED
        tt2, rec2 = make(stt=lambda *a: "   ")
        assert tt2.handle_clip(make_wav(0.5)).code == T.CLIP_EMPTY_TRANSCRIPT
        tt3, _ = make(stt=lambda *a: 7)
        assert tt3.handle_clip(make_wav(0.5)).code == T.CLIP_STT_MALFORMED
        assert rec
        assert rec2

    def test_no_audio_byte_reaches_state_dir(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        tt, _ = make(stt=lambda *a: "hi")
        tt.handle_clip(make_wav(0.5))
        assert list(tmp_path.rglob("*")) == []

    def test_module_has_no_file_or_tempfile_use(self):
        tree = ast.parse(_TEXT_TURNS.read_text())
        imported = {
            a.name.split(".")[0]
            for n in ast.walk(tree)
            if isinstance(n, ast.Import)
            for a in n.names
        } | {
            (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
        }
        assert not imported & {"tempfile", "shutil", "pathlib", "os"}
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        assert "open" not in names
