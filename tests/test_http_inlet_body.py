"""Part of the `test_http_inlet` tests (split by theme; helpers in `_http_inlet_support`)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from embodiment.http import server as s
from tests import _http_inlet_support as _support
from tests._http_inlet_support import FakeStore, Rig, event

store = _support.store
rig = _support.rig


class TestABadBody:
    def test_a_body_that_is_not_json_is_a_400(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.send("POST", s.INLET_ROUTE, b"not json")
        assert status == 400
        assert body["code"] == s.BAD_REQUEST_CODE
        assert store.calls == []

    def test_a_json_list_is_a_400(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.post_event([event()])
        assert status == 400
        assert body["code"] == s.BAD_REQUEST_CODE
        assert store.calls == []

    @pytest.mark.parametrize(
        "bad",
        [
            {"id": None},
            {"id": ""},
            {"id": "has space"},
            {"id": "x" * 161},
            {"id": 7},
            {"source": ""},
            {"source": "a\nb"},
            {"source": "s" * (s.INLET_NAME_MAX_CHARS + 1)},
            {"type": None},
            {"type": "t\x00"},
            {"text": "   "},
            {"text": ["a"]},
            {"text": "lone \ud800 surrogate"},
            {"level": "LOUD"},
            {"level": 3},
            {"time": True},
            {"time": -1},
            {"time": float("inf")},
            {"time": "t" * (s.INLET_TIME_MAX_CHARS + 1)},
            {"run_id": "no spaces"},
            {"conversation": 4},
        ],
    )
    def test_each_malformed_field_is_a_400_and_stores_nothing(
        self, rig: Rig, store: FakeStore, bad: dict[str, Any]
    ) -> None:
        raw = json.dumps(event(**bad), allow_nan=True).encode("utf-8", "surrogatepass")
        status, body = rig.send("POST", s.INLET_ROUTE, raw)
        assert status == 400
        assert body["code"] == s.INLET_BAD_EVENT_CODE
        assert store.calls == []

    @pytest.mark.parametrize("missing", ["id", "source", "type", "text"])
    def test_each_required_field_is_required(
        self, rig: Rig, store: FakeStore, missing: str
    ) -> None:
        payload = event()
        del payload[missing]
        status, body = rig.post_event(payload)
        assert status == 400
        assert body["code"] == s.INLET_BAD_EVENT_CODE
        assert store.calls == []

    def test_text_keeps_its_newlines(self, rig: Rig, store: FakeStore) -> None:
        rig.post_event(event(text="line one\nline two"))
        assert store.calls[0]["text"] == "line one\nline two"
