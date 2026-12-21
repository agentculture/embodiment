"""Part of the `test_http_personas` tests (split by theme; helpers in `_http_personas_support`)."""

from __future__ import annotations

import json
from typing import Any

from embodiment.personas import BUILTIN_ID
from tests import _http_personas_support as _support
from tests import test_daemon_models as models
from tests._http_personas_support import PERSONA, ROUTES, _send
from tests._http_server_support import MARKER_GATEWAY_KEY, MARKER_SECRET

fake = _support.fake
live = _support.live
harness = _support.harness


class TestAgainstTheDaemon:
    def test_persona_crud_through_the_store(self, live: Any) -> None:
        h, built = live
        status, body = _send(built, "POST", "/api/personas", PERSONA)
        assert status == 200
        assert body["persona"]["id"] == "ada"
        assert (
            _send(built, "PUT", "/api/personas/ada", {"name": "Ada2"})[1]["persona"]["name"]
            == "Ada2"
        )
        listing = _send(built, "GET", "/api/personas")[1]
        assert [p["id"] for p in listing["personas"]] == [listing["builtin_id"], "ada"]
        assert (
            _send(built, "PUT", f"/api/personas/{listing['builtin_id']}", {"name": "x"})[0] == 409
        )
        assert _send(built, "DELETE", "/api/personas/ada")[0] == 200
        assert _send(built, "DELETE", "/api/personas/ada")[0] == 404
        assert _send(built, "POST", "/api/personas", {"name": "a", "language": "xx"})[0] == 400
        assert _send(built, "POST", "/api/personas", {"persona_id": "z", "name": "a"})[0] == 400

    def test_models_snapshot_has_the_voice_state(self, live: Any) -> None:
        h, built = live
        status, body = _send(built, "GET", "/api/models")
        assert status == 200
        by_role = {r["role"]: r for r in body["roles"]}
        assert by_role["worker"]["voice"] == "unmeasured"
        assert by_role["worker"]["voice_p90_s"] is None
        assert body["stale"] is False
        assert body["age_s"] == 1.0
        assert body["conversation_role"] == "senses"

    def test_chat_settings_land_and_a_refusal_changes_nothing(self, live: Any) -> None:
        h, built = live
        _send(built, "POST", "/api/personas", PERSONA)
        for bad in ({"persona": "ghost"}, {"model": "nope"}, {"language": "fr"}):
            status, body = _send(built, "POST", "/api/chat", {"message": "hi", **bad})
            assert status == 400, bad
            assert body["error"]["code"] in {"unknown_persona", "unknown_model", "bad_language"}
        assert h.app.conversation_persona_id() == BUILTIN_ID
        assert h.app.conversation_language() is None
        good = {"message": "hi", "persona": "ada", "model": "worker", "language": "he"}
        assert _send(built, "POST", "/api/chat", good)[0] == 200
        assert h.app.conversation_persona_id() == "ada"
        assert h.app.conversation_role() == "worker"
        assert h.app.conversation_language() == "he"

    def test_models_report_the_live_conversations_choices_for_a_reload(self, live: Any) -> None:
        h, built = live
        fresh = _send(built, "GET", "/api/models")[1]["conversation"]
        assert fresh == {"persona": None, "model": None, "language": None}
        _send(built, "POST", "/api/personas", PERSONA)
        good = {"message": "hi", "persona": "ada", "model": "worker", "language": "en"}
        assert _send(built, "POST", "/api/chat", good)[0] == 200
        chosen = _send(built, "GET", "/api/models")[1]["conversation"]
        assert chosen == {"persona": "ada", "model": "worker", "language": "en"}

    def test_a_persona_alone_reports_no_chosen_model(self, live: Any) -> None:
        _, built = live
        _send(built, "POST", "/api/personas", PERSONA)
        assert _send(built, "POST", "/api/chat", {"message": "hi", "persona": "ada"})[0] == 200
        choice = _send(built, "GET", "/api/models")[1]["conversation"]
        assert choice["persona"] == "ada"
        assert choice["model"] is None  # the persona's own default role applies

    def test_a_setting_for_an_unknown_conversation_is_a_404(self, live: Any) -> None:
        _, built = live
        status, body = _send(
            built, "POST", "/api/chat", {"message": "hi", "conversation": "nope", "persona": "gwen"}
        )
        assert status == 404

    def test_new_conversation_settings_apply_to_the_new_one(self, live: Any) -> None:
        h, built = live
        _send(built, "POST", "/api/personas", PERSONA)
        h.app.controls().chat("first")
        old = h.app.conversation_persona_id()
        status, _ = _send(
            built, "POST", "/api/conversation/new", {"persona": "ada", "language": "none"}
        )
        assert status == 200
        assert old != "ada"
        assert h.app.conversation_persona_id() == "ada"
        assert h.app.conversation_language() == "none"

    def test_status_reports_snapshot_roles_and_each_conversations_settings(self, live: Any) -> None:
        h, built = live
        _send(built, "POST", "/api/personas", PERSONA)
        _send(built, "POST", "/api/chat", {"message": "hi", "persona": "ada", "model": "worker"})
        status, body = _send(built, "GET", "/api/status")
        assert status == 200
        m = body["daemon"]["models"]
        assert m["age_s"] == 1.0
        assert [r["role"] for r in m["roles"]] == ["senses", "worker"]
        assert "voice_latency" in m
        (live_conv,) = [c for c in m["conversations"] if c["live"]]
        assert live_conv["persona"] == "ada"
        assert live_conv["role"] == "worker"

    def test_the_language_override_composes_with_a_copy_and_is_recorded(self, live: Any) -> None:
        h, built = live
        _send(built, "POST", "/api/personas", PERSONA)
        _send(built, "POST", "/api/chat", {"message": "hi", "persona": "ada", "language": "he"})
        assert h.app.personas.get("ada").language == "en"  # the stored persona is untouched
        records = models._assistant_records(h.state)
        assert records[-1]["persona"] == "ada"
        assert records[-1]["language"] == "he"

    def test_no_secret_or_key_is_in_any_response(self, live: Any) -> None:
        h, built = live
        seen = []
        for method, path, payload in ROUTES + [("GET", "/api/status", None)]:
            raw = built.request(
                method,
                path,
                body=None if payload is None else json.dumps(payload).encode(),
                hdrs=built.headers(Content_Type="application/json"),
            )[1].decode()
            seen.append(raw)
        for text in seen:
            assert MARKER_SECRET not in text
            assert MARKER_GATEWAY_KEY not in text
