"""The model seam and the attack surface."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from embodiment.audio.endpoint import EndpointCloseReport, NullEndpoint
from embodiment.bus import Bus
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from tests import _daemon_app_support as _support
from tests._daemon_app_support import make_complete, silent_pcm
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEars, FakeEndpoint

harness = _support.harness


class TestModelSeam:
    """:func:`http_complete` — shaped here, dialled for real only in ``t21``."""

    def _capture(self, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> list[Any]:
        seen: list[Any] = []

        class FakeResponse:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def read(self) -> bytes:
                return json.dumps(payload).encode("utf-8")

        def fake_urlopen(request: Any, timeout: float = 0) -> Any:
            seen.append(request)
            return FakeResponse()

        monkeypatch.setattr(app_module.urllib.request, "urlopen", fake_urlopen)
        return seen

    def test_the_role_is_the_model_and_the_key_is_a_header(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._capture(
            monkeypatch,
            {
                "choices": [{"message": {"content": "שלום"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 9},
            },
        )
        response = app_module.http_complete(
            [{"role": "user", "content": "היי"}],
            gateway_url="http://gateway.invalid/",
            api_key="SECRETKEY",
            role="senses",
        )
        assert response.content == "שלום"
        assert (response.prompt_tokens, response.completion_tokens) == (7, 9)
        request = seen[0]
        assert request.full_url == "http://gateway.invalid/v1/chat/completions"
        assert "SECRETKEY" not in request.full_url
        assert request.headers["Authorization"] == "Bearer SECRETKEY"
        body = json.loads(request.data.decode("utf-8"))
        assert body["model"] == "senses"
        assert body["messages"] == [{"role": "user", "content": "היי"}]
        assert "tools" not in body

    def test_a_non_http_origin_is_refused_before_any_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._capture(monkeypatch, {})
        with pytest.raises(ValueError):
            app_module.http_complete([], gateway_url="file:///etc/passwd")
        assert seen == []

    def test_a_malformed_body_still_yields_a_model_response(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._capture(monkeypatch, {"choices": []})
        response = app_module.http_complete([], gateway_url="http://gateway.invalid")
        assert response.content == ""

    def test_a_gateway_shaped_tool_call_keeps_its_name_and_parsed_arguments(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The first live clip probe after ``d7``: every call arrived nameless.

        The gateway speaks the OpenAI shape (``function.name``, ``arguments``
        as a JSON string); the contract reads a flat one. Unconverted, the
        registry saw ``""`` and recorded ``tool-unknown`` on every turn.
        """
        self._capture(
            monkeypatch,
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "remember",
                                        "arguments": '{"fact": "המפתח במגירה"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )
        response = app_module.http_complete([], gateway_url="http://gateway.invalid")
        assert response.content == ""
        assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
            ("call_1", "remember", {"fact": "המפתח במגירה"})
        ]

    def test_unparseable_or_odd_tool_call_arguments_never_kill_the_reply(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._capture(
            monkeypatch,
            {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "a",
                                    "function": {"name": "remember", "arguments": "{not json"},
                                },
                                {"id": "b", "function": {"name": "remember", "arguments": ""}},
                                {
                                    "id": "c",
                                    "function": {"name": "remember", "arguments": "[1, 2]"},
                                },
                                {"id": "d", "name": "flat", "arguments": {"x": 1}},
                                "not-a-call",
                            ]
                        }
                    }
                ]
            },
        )
        response = app_module.http_complete([], gateway_url="http://gateway.invalid")
        assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
            ("a", "remember", {}),
            ("b", "remember", {}),
            ("c", "remember", {}),
            ("d", "flat", {"x": 1}),
        ]

    def test_blank_or_missing_tool_call_fields_become_empty_never_absent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The branches the odd-arguments test does not reach, pinned before a
        refactor moved them: whitespace-only arguments, no ``arguments`` key at
        all, no ``id``, and a ``tool_calls`` that is not a list."""
        self._capture(
            monkeypatch,
            {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"id": "w", "function": {"name": "remember", "arguments": "  "}},
                                {"function": {"name": "remember"}},
                                {"id": "n", "function": {"name": None, "arguments": 7}},
                            ]
                        }
                    }
                ]
            },
        )
        response = app_module.http_complete([], gateway_url="http://gateway.invalid")
        assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
            ("w", "remember", {}),
            ("", "remember", {}),
            ("n", "", {}),
        ]
        assert app_module._wire_tool_calls("not-a-list") == []
        assert app_module._wire_tool_calls(None) == []

    def test_deeply_nested_arguments_become_empty_not_a_failed_turn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Post-wave review: ``json.loads`` on a deep ``[[[[…`` raises
        ``RecursionError``, not ``ValueError``; it escaped ``_wire_tool_calls``
        and ``http_complete`` and folded the whole turn as a failure. The
        arguments become ``{}`` and the tool refuses on its own vocabulary.

        The review's ~3 KB (depth 1500) does NOT raise on this rig's
        CPython 3.12.12, whose C recursion limit is higher; depth 20 000
        (~40 KB, well inside a chat completion) does. The depth is measured
        here rather than assumed, so the test fails on the base wherever the
        interpreter's limit sits below it."""
        depth = 20_000
        nested = "[" * depth + "]" * depth
        with pytest.raises(RecursionError):
            json.loads(nested)
        self._capture(
            monkeypatch,
            {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "deep",
                                    "function": {"name": "remember", "arguments": nested},
                                }
                            ],
                        }
                    }
                ]
            },
        )
        response = app_module.http_complete([], gateway_url="http://gateway.invalid")
        assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
            ("deep", "remember", {})
        ]
        assert app_module._wire_tool_arguments(nested) == {}


# ── the attack surface ────────────────────────────────────────────────────────


class TestAttacks:
    def test_no_record_or_log_carries_what_was_said(self, harness: Any, tmp_path: Path) -> None:
        marker = "MARKERCANARY7788"

        def exploding_synth(sentence: str, config: Any) -> bytes:
            raise RuntimeError(f"tts blew up on {marker}")

        h = harness(synthesize=exploding_synth, complete=make_complete(f"reply {marker}"))
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(f"user said {marker}")

        blob = json.dumps([r.to_dict() for r in h.state.ledger.read_all()], ensure_ascii=False)
        assert marker not in blob, blob
        assert marker not in json.dumps(h.app.status(), ensure_ascii=False)
        non_speech = [e.to_dict() for e in h.events() if e.kind not in ("transcript", "reply")]
        assert marker not in json.dumps(non_speech, ensure_ascii=False)

    def test_a_ten_thousand_character_transcript_is_survived(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn("א" * 10_000)
        assert result.spoken == REPLY

    def test_a_transcript_of_control_characters_is_survived(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        for text in ("\x00\x01\x02", "  \u0085", "\u202e​", "```", ""):
            assert isinstance(h.app.run_turn(text).spoken, str)

    def test_a_non_string_transcript_never_raises(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        for text in (None, 17, b"bytes", {"a": 1}):
            assert isinstance(h.app.run_turn(text).spoken, str)  # type: ignore[arg-type]

    def test_ten_thousand_frames_do_not_grow_without_bound(self, harness: Any) -> None:
        endpoint = FakeEndpoint()
        h = harness(endpoints=lambda: endpoint)
        h.app.start()
        frame = silent_pcm()
        for _ in range(10_000):
            endpoint.on_frame(frame)
        assert len(h.ears.sent) == 10_000
        assert h.app.status()["audio"]["frames_captured"] == 10_000

    def test_a_bus_that_raises_never_stops_a_turn(self, harness: Any, tmp_path: Path) -> None:
        class HostileBus(Bus):
            def publish(self, kind: str, data: Any = None) -> Any:
                if kind == "turn":
                    raise RuntimeError("bus exploded")
                return super().publish(kind, data)

        bus = HostileBus()
        h = harness(bus=bus)
        h.app.attach_ear("host", FakeEndpoint())
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert app_module.APP_PUBLISH_FAILED in h.ledger_codes()

    def test_an_endpoint_that_raises_on_every_call_is_survived(self, harness: Any) -> None:
        class Hostile(FakeEndpoint):
            def stop_capture(self) -> None:
                raise RuntimeError("no")

            def detach(self) -> None:
                raise RuntimeError("no")

            def close(self, deadline: float) -> EndpointCloseReport:
                raise RuntimeError("no")

        h = harness()
        h.app.attach_ear("host", Hostile())
        outcome = h.app.detach_ear()
        assert outcome.attached is False
        assert app_module.APP_EAR_DETACH_FAILED in h.ledger_codes()

    def test_concurrent_attaches_never_leave_two_ears(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        endpoints = [FakeEndpoint(name=f"e{i}") for i in range(12)]
        barrier = threading.Barrier(len(endpoints))

        def attach(index: int) -> None:
            barrier.wait(timeout=5)
            h.app.attach_ear(f"e{index}", endpoints[index])

        threads = [threading.Thread(target=attach, args=(i,)) for i in range(len(endpoints))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        capturing = [e for e in endpoints if e.capturing]
        assert len(capturing) == 1, [e.name for e in capturing]

    def test_status_survives_every_seam_raising_on_attribute_access(self, harness: Any) -> None:
        """Found by attacking: one hostile seam used to blank the whole report."""

        class Exploding:
            def __getattr__(self, name: str) -> Any:
                raise RuntimeError("no")

        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.app._ears = Exploding()
        h.app._voice = Exploding()
        h.app._server = Exploding()
        status = h.app.status()
        assert status["ear"]["active"] == "host"
        assert status["ears"] == {"unavailable": True}
        assert status["voice"] == {"unavailable": True}
        h.app._ears = FakeEars()
        h.app._voice = None
        h.app._server = None

    def test_the_null_endpoint_is_a_legal_ear(self, harness: Any) -> None:
        h = harness()
        handover = h.app.attach_ear("null", NullEndpoint())
        assert handover.attached is True
        assert h.app.run_turn(SPEECH).spoken == REPLY
