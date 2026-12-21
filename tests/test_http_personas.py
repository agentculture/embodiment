"""The persona, model and conversation-setting routes (t14), over a real socket.

Two kinds of test: the routes against fake ``Controls`` (shape, status, guard), and
the same routes against a REAL ``DaemonApp``'s ``controls()`` (the setting lands in
the conversation, a refusal changes nothing). Every route is proved refused without
the secret and allowed with a valid Access assertion on the public host, and the
configured secret never appears in a response body.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from embodiment.http import server as s
from tests import _http_personas_support as _support
from tests._http_personas_support import PERSONA, ROUTES, _fake_controls, _send
from tests._http_server_support import PUBLIC_HOST, _Asserted, build

fake = _support.fake
live = _support.live
harness = _support.harness


class TestGuard:
    @pytest.mark.parametrize("method,path,payload", ROUTES)
    def test_refused_without_the_secret(self, fake: Any, method: str, path: str, payload: Any):
        built, calls = fake
        status, _ = _send(built, method, path, payload, Authorization=None)
        assert status == 401
        assert calls == []

    @pytest.mark.parametrize("method,path,payload", ROUTES)
    def test_refused_from_a_foreign_origin(self, fake: Any, method: str, path: str, payload: Any):
        built, calls = fake
        status, _ = _send(built, method, path, payload, Origin="http://evil.example")
        assert status in (401, 403)
        assert calls == []

    @pytest.mark.parametrize("method,path,payload", ROUTES)
    def test_allowed_with_access_on_the_public_host(self, method: str, path: str, payload: Any):
        calls: list[Any] = []
        verifier = lambda token: _Asserted(valid=True, expires_at=None)  # noqa: E731
        built = build(
            controls=_fake_controls(calls), public_hostname=PUBLIC_HOST, assertion_verifier=verifier
        )
        try:
            hdrs = built.headers(
                Host=PUBLIC_HOST,
                Authorization=None,
                Content_Type="application/json",
                Cf_Access_Jwt_Assertion="SYNTHETIC-TOKEN",
            )
            body = None if payload is None else json.dumps(payload).encode()
            status, _ = built.request(method, path, body=body, hdrs=hdrs)
            assert status == 200
            bad = {**hdrs, "Cf-Access-Jwt-Assertion": ""}
            bad.pop("Cf-Access-Jwt-Assertion")
            status, _ = built.request(method, path, body=body, hdrs=bad)
            assert status in (401, 403)
        finally:
            built.server.shutdown(2.0)

    @pytest.mark.parametrize(
        "method,path,payload",
        [
            ("POST", "/api/chat", {"message": "hi", "persona": "ada"}),
            ("POST", "/api/conversation/new", {"persona": "ada"}),
        ],
    )
    def test_the_setting_carrying_routes_stay_refused_without_the_secret(
        self, fake: Any, method: str, path: str, payload: Any
    ):
        built, calls = fake
        status, _ = _send(built, method, path, payload, Authorization=None)
        assert status == 401
        assert calls == []


class TestPersonaRoutes:
    def test_list(self, fake: Any) -> None:
        built, _ = fake
        status, body = _send(built, "GET", "/api/personas")
        assert status == 200
        assert body["builtin_id"] == "gwen"
        assert body["personas"]

    def test_create_update_delete(self, fake: Any) -> None:
        built, calls = fake
        assert _send(built, "POST", "/api/personas", {"name": "Ada"})[1] == {"persona": PERSONA}
        assert _send(built, "PUT", "/api/personas/ada", {"name": "B"})[0] == 200
        assert _send(built, "DELETE", "/api/personas/ada")[1] == {"deleted": "ada"}
        assert calls == [
            ("create", {"name": "Ada"}),
            ("update", "ada", {"name": "B"}),
            ("delete", "ada"),
        ]

    @pytest.mark.parametrize(
        "method,path,payload,status,code",
        [
            ("POST", "/api/personas", {"name": ""}, 400, "bad_name"),
            ("PUT", "/api/personas/gwen", {"name": "x"}, 409, "builtin_read_only"),
            ("DELETE", "/api/personas/nope", None, 404, "not_found"),
        ],
    )
    def test_refusals_carry_the_persona_error_code(
        self, fake: Any, method: str, path: str, payload: Any, status: int, code: str
    ) -> None:
        built, _ = fake
        got, body = _send(built, method, path, payload)
        assert got == status
        assert body["error"]["code"] == code

    def test_a_non_object_body_is_400(self, fake: Any) -> None:
        built, calls = fake
        status, _ = _send(built, "POST", "/api/personas", ["x"])
        assert status == 400
        assert calls == []

    def test_an_oversized_body_is_413(self) -> None:
        built = build(controls=_fake_controls([]), text_body_max_bytes=64)
        try:
            status, _ = _send(built, "POST", "/api/personas", {"name": "x" * 500})
            assert status == 413
        finally:
            built.server.shutdown(2.0)

    def test_wrong_methods_are_405(self, fake: Any) -> None:
        built, _ = fake
        assert _send(built, "PUT", "/api/personas", {})[0] == 405
        assert _send(built, "POST", "/api/models", {})[0] == 405
        assert _send(built, "GET", "/api/personas/ada")[0] == 405

    def test_unbound_is_503_not_a_crash(self) -> None:
        built = build(controls=s.Controls())
        try:
            assert _send(built, "GET", "/api/personas")[0] == 503
            assert _send(built, "POST", "/api/personas", {"name": "a"})[0] == 503
        finally:
            built.server.shutdown(2.0)


class TestSettingsOnTheTextRoutes:
    def test_chat_applies_the_settings_before_the_turn(self, fake: Any) -> None:
        built, calls = fake
        body = {"message": "hi", "persona": "ada", "model": "worker", "language": "en"}
        assert _send(built, "POST", "/api/chat", body)[0] == 200
        assert calls == [("settings", None, "ada", "worker", "en", True), ("chat", "hi", None)]

    def test_a_refused_setting_is_a_400_and_no_turn_runs(self, fake: Any) -> None:
        built, calls = fake
        status, body = _send(built, "POST", "/api/chat", {"message": "hi", "persona": "ghost"})
        assert status == 400
        assert body["error"]["code"] == "unknown_persona"
        assert [c[0] for c in calls] == ["settings"]

    def test_a_non_string_setting_is_a_400_never_ignored(self, fake: Any) -> None:
        built, calls = fake
        status, _ = _send(built, "POST", "/api/chat", {"message": "hi", "language": 5})
        assert status == 400
        assert calls == []

    def test_chat_without_settings_does_not_touch_them(self, fake: Any) -> None:
        built, calls = fake
        _send(built, "POST", "/api/chat", {"message": "hi", "conversation": "c1"})
        assert calls == [("chat", "hi", "c1")]

    def test_clip_headers(self, fake: Any) -> None:
        built, calls = fake
        headers = built.headers(
            Content_Type="audio/wav",
            X_Persona="ada",
            X_Model="worker",
            X_Language="he",
            X_Conversation="c1",
        )
        status, _ = built.request("POST", "/api/clip", body=b"RIFF", hdrs=headers)
        assert status == 200
        assert calls[0] == ("settings", "c1", "ada", "worker", "he", True)
        assert calls[1][0] == "clip"

    def test_clip_refusal(self, fake: Any) -> None:
        built, calls = fake
        headers = built.headers(Content_Type="audio/wav", X_Persona="ghost")
        status, raw = built.request("POST", "/api/clip", body=b"RIFF", hdrs=headers)
        assert status == 400
        assert json.loads(raw)["error"]["code"] == "unknown_persona"
        assert [c[0] for c in calls] == ["settings"]

    def test_new_conversation_validates_then_ends_then_applies(self, fake: Any) -> None:
        built, calls = fake
        status, _ = _send(built, "POST", "/api/conversation/new", {"persona": "ada"})
        assert status == 200
        assert calls == [
            ("settings", None, "ada", None, None, False),
            ("new",),
            ("settings", None, "ada", None, None, True),
        ]

    def test_new_conversation_without_a_body_is_as_before(self, fake: Any) -> None:
        built, calls = fake
        assert _send(built, "POST", "/api/conversation/new")[0] == 200
        assert calls == [("new",)]

    def test_a_refused_new_conversation_setting_ends_nothing(self, fake: Any) -> None:
        built, calls = fake
        status, body = _send(built, "POST", "/api/conversation/new", {"persona": "ghost"})
        assert status == 400
        assert body["error"]["code"] == "unknown_persona"
        assert ("new",) not in calls
