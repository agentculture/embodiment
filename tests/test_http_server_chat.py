"""Part of the `test_http_server` tests (split by theme; helpers in `_http_server_support`)."""

from __future__ import annotations

import http.client
import json
import threading
import time
from typing import Any

import pytest

from embodiment.http import server as s
from tests._http_server_support import SYNTHETIC_REPLY, build, post_json


class TestChatRoute:
    def test_a_chat_turn_answers_the_web_clients_contract(self) -> None:
        seen: list[Any] = []
        source = {"source": "s", "title": "t", "date": "d", "start": 0, "end": 1, "text": "x"}

        def chat(message: Any) -> dict[str, Any]:
            seen.append(message)
            return {
                "ok": True,
                "reply": SYNTHETIC_REPLY,
                "sources": [source],
                "turn_serial": 7,
                "turn_ref": "ref7",
                "code": "",
                "http_status": 200,
            }

        built = build(controls=s.Controls(chat=chat))
        try:
            status, body = post_json(built, "/api/chat", {"message": "synthetic question"})
            payload = json.loads(body)
            assert status == 200
            assert seen == ["synthetic question"]
            assert payload["reply"] == SYNTHETIC_REPLY
            assert payload["sources"] == [source]
            assert payload["turn_serial"] == 7
            assert payload["turn_ref"] == "ref7"
        finally:
            built.server.shutdown(2.0)

    def test_a_chosen_silence_is_told_in_the_answer_and_only_then(self) -> None:
        answers = iter(
            [
                {"ok": True, "reply": "", "silent": True, "turn_serial": 2},
                {"ok": True, "reply": SYNTHETIC_REPLY, "silent": False, "turn_serial": 3},
                {"ok": True, "reply": SYNTHETIC_REPLY, "silent": "yes", "turn_serial": 4},
            ]
        )
        built = build(controls=s.Controls(chat=lambda message: next(answers)))
        try:
            silent = json.loads(post_json(built, "/api/chat", {"message": "a"})[1])
            normal = json.loads(post_json(built, "/api/chat", {"message": "b"})[1])
            odd = json.loads(post_json(built, "/api/chat", {"message": "c"})[1])
            assert silent["silent"] is True
            assert silent["reply"] == ""
            assert "silent" not in normal
            assert "silent" not in odd
        finally:
            built.server.shutdown(2.0)

    def test_the_text_layers_refusal_keeps_its_code_and_status(self) -> None:
        refusal = {"ok": False, "code": "refused-empty", "http_status": 422}
        built = build(controls=s.Controls(chat=lambda message: refusal))
        try:
            status, body = post_json(built, "/api/chat", {"message": ""})
            assert status == 422
            assert json.loads(body)["code"] == "refused-empty"
            assert s.TEXT_REFUSED_CODE in built.server.status()["degradation_counts"]
        finally:
            built.server.shutdown(2.0)

    def test_an_unbound_chat_is_a_recorded_503(self) -> None:
        built = build()
        try:
            status, body = post_json(built, "/api/chat", {"message": "hi"})
            assert status == 503
            assert json.loads(body)["code"] == s.CONTROL_UNBOUND_CODE
        finally:
            built.server.shutdown(2.0)

    def test_a_body_that_is_not_a_json_object_is_a_400(self) -> None:
        built = build(controls=s.Controls(chat=lambda m: {"ok": True}))
        try:
            status, body = built.request(
                "POST", "/api/chat", body=b"[1]", hdrs=built.headers(Content_Type="x/y")
            )
            assert status == 400
            assert json.loads(body)["code"] == s.BAD_REQUEST_CODE
        finally:
            built.server.shutdown(2.0)

    def test_a_chat_body_over_the_text_bound_is_413_before_the_callable(self) -> None:
        calls: list[Any] = []
        built = build(controls=s.Controls(chat=lambda m: calls.append(m) or {"ok": True}))
        try:
            big = b'{"message": "' + b"x" * s.TEXT_BODY_MAX_BYTES + b'"}'
            status, _ = built.request("POST", "/api/chat", body=big, hdrs=built.headers())
            assert status == 413
            assert calls == []
        finally:
            built.server.shutdown(2.0)

    def test_the_text_bound_admits_a_full_length_message_of_wide_characters(self) -> None:
        text = "\u4e2d" * 4000  # 3 bytes each in UTF-8
        built = build(controls=s.Controls(chat=lambda m: {"ok": True, "reply": "r"}))
        try:
            body = json.dumps({"message": text}, ensure_ascii=False).encode("utf-8")
            assert len(body) <= s.TEXT_BODY_MAX_BYTES
            status, _ = built.request("POST", "/api/chat", body=body, hdrs=built.headers())
            assert status == 200
        finally:
            built.server.shutdown(2.0)

    def test_chat_is_guarded_like_every_control(self) -> None:
        built = build(controls=s.Controls(chat=lambda m: {"ok": True}))
        try:
            status, _ = post_json(built, "/api/chat", {"message": "x"}, Authorization=None)
            assert status == 401
            status, _ = post_json(
                built, "/api/chat", {"message": "x"}, Origin="https://evil.example"
            )
            assert status == 403
        finally:
            built.server.shutdown(2.0)


class TestSlowTextCallablesAnswerInsideTheirOwnBound:
    def test_a_slow_chat_is_a_503_inside_the_chat_bound_not_the_control_bound(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(chat=lambda m: (release.wait(30), {})[1]),
            control_timeout_s=30.0,
            chat_timeout_s=0.4,
        )
        try:
            started = time.monotonic()
            status, body = post_json(built, "/api/chat", {"message": "x"})
            assert status == 503
            assert json.loads(body)["code"] == s.CONTROL_TIMEOUT_CODE
            assert time.monotonic() - started < 3.0
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_chat_is_not_cut_short_by_the_short_control_bound(self) -> None:
        def slowish(message: Any) -> dict[str, Any]:
            time.sleep(0.5)
            return {"ok": True, "reply": "late but whole"}

        built = build(controls=s.Controls(chat=slowish), control_timeout_s=0.1, chat_timeout_s=5.0)
        try:
            status, body = post_json(built, "/api/chat", {"message": "x"})
            assert status == 200
            assert json.loads(body)["reply"] == "late but whole"
        finally:
            built.server.shutdown(2.0)

    def test_a_slow_speak_and_a_slow_clip_are_503s_inside_their_bounds(self) -> None:
        release = threading.Event()
        built = build(
            controls=s.Controls(
                speak=lambda t: (release.wait(30), {})[1],
                clip=lambda a, d: (release.wait(30), {})[1],
            ),
            speak_timeout_s=0.3,
            clip_timeout_s=0.3,
        )
        try:
            started = time.monotonic()
            status, _ = post_json(built, "/api/speak", {"text": "x"})
            assert status == 503
            status, _ = built.request(
                "POST", "/api/clip", body=b"RIFFxxxx", hdrs=built.headers(Content_Type="audio/wav")
            )
            assert status == 503
            assert time.monotonic() - started < 4.0
        finally:
            release.set()
            built.server.shutdown(2.0)

    def test_a_raising_chat_is_a_recorded_500_not_a_traceback(self) -> None:
        def boom(message: Any) -> dict[str, Any]:
            raise RuntimeError("SYNTHETIC-INTERNALS")

        built = build(controls=s.Controls(chat=boom))
        try:
            status, body = post_json(built, "/api/chat", {"message": "x"})
            assert status == 500
            assert b"SYNTHETIC-INTERNALS" not in body
            assert s.CONTROL_FAILED_CODE in built.server.status()["degradation_counts"]
        finally:
            built.server.shutdown(2.0)


class TestTheBoundsAreDerivedNotPicked:
    def test_chat_covers_recall_plus_every_completion(self) -> None:
        assert (
            s.DEFAULT_CHAT_TIMEOUT_S
            > s.CHAT_RECALL_S + s.CHAT_MAX_COMPLETIONS * s.CHAT_COMPLETION_S
        )
        assert s.DEFAULT_CHAT_TIMEOUT_S > s.DEFAULT_CONTROL_TIMEOUT_S

    def test_recall_mirrors_the_memory_layers_deadline(self) -> None:
        from embodiment import memory

        assert s.CHAT_RECALL_S == memory.DEFAULT_DEADLINE

    def test_speak_and_clip_cover_the_text_layers_own_deadlines(self) -> None:
        from embodiment.daemon import text_turns as tt

        assert s.DEFAULT_SPEAK_TIMEOUT_S > tt.SPEAK_DEADLINE_S
        assert s.DEFAULT_CLIP_TIMEOUT_S > tt.STT_DEADLINE_S + s.DEFAULT_CHAT_TIMEOUT_S

    def test_the_clip_read_deadline_follows_the_byte_cap(self) -> None:
        from embodiment.daemon import text_turns as tt

        assert s.CLIP_READ_DEADLINE_S == pytest.approx(
            tt.MAX_CLIP_BYTES / s.CLIP_UPLINK_FLOOR_BYTES_PER_S
        )
        assert s.ServerConfig().clip_read_deadline_s == s.CLIP_READ_DEADLINE_S

    def test_the_text_body_bound_fits_the_longest_message_at_four_bytes_a_character(self) -> None:
        from embodiment.daemon import text_turns as tt

        assert s.TEXT_BODY_MAX_BYTES >= tt.MAX_TEXT_CHARS * 4


class TestSpeakRoute:
    def test_speak_returns_a_non_empty_wav_body(self) -> None:
        wav = b"RIFF\x00\x00\x00\x00WAVEsynthetic"
        seen: list[Any] = []

        def speak(text: Any) -> dict[str, Any]:
            seen.append(text)
            return {"ok": True, "audio": wav, "content_type": "audio/wav"}

        built = build(controls=s.Controls(speak=speak))
        try:
            conn = http.client.HTTPConnection("127.0.0.1", built.port, timeout=5)
            conn.request(
                "POST",
                "/api/speak",
                body=json.dumps({"text": "synthetic line"}).encode(),
                headers=built.headers(Content_Type="application/json"),
            )
            response = conn.getresponse()
            data = response.read()
            conn.close()
            assert response.status == 200
            assert response.getheader("Content-Type") == "audio/wav"
            assert data == wav
            assert seen == ["synthetic line"]
        finally:
            built.server.shutdown(2.0)

    @pytest.mark.parametrize("truncated", [True, False])
    def test_a_cut_speak_answer_says_so_in_a_header(self, truncated: bool) -> None:
        # Code review of #110: read-aloud must not report heard a unit whose audio was cut.
        wav = b"RIFF\x00\x00\x00\x00WAVEsynthetic"
        speak = lambda t: {"ok": True, "audio": wav, "truncated": truncated}  # noqa: E731
        built = build(controls=s.Controls(speak=speak))
        try:
            conn = http.client.HTTPConnection("127.0.0.1", built.port, timeout=5)
            conn.request(
                "POST",
                "/api/speak",
                body=json.dumps({"text": "synthetic line"}).encode(),
                headers=built.headers(Content_Type="application/json"),
            )
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 200
            expected = "1" if truncated else None
            assert response.getheader(s.SPEAK_TRUNCATED_HEADER) == expected
        finally:
            built.server.shutdown(2.0)

    def test_speak_with_no_audio_is_a_json_error_not_an_empty_200(self) -> None:
        built = build(controls=s.Controls(speak=lambda t: {"ok": True, "audio": b""}))
        try:
            status, body = post_json(built, "/api/speak", {"text": "x"})
            assert status == 502
            assert json.loads(body)["code"] == "speak-no-audio"
        finally:
            built.server.shutdown(2.0)

    def test_a_speak_refusal_keeps_its_status(self) -> None:
        refusal = {"ok": False, "code": "speak-no-tts", "http_status": 503}
        built = build(controls=s.Controls(speak=lambda t: refusal))
        try:
            status, body = post_json(built, "/api/speak", {"text": "x"})
            assert status == 503
            assert json.loads(body)["code"] == "speak-no-tts"
        finally:
            built.server.shutdown(2.0)

    def test_an_unbound_speak_is_503(self) -> None:
        built = build()
        try:
            status, _ = post_json(built, "/api/speak", {"text": "x"})
            assert status == 503
        finally:
            built.server.shutdown(2.0)
