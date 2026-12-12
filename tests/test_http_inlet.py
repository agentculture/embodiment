"""The event inlet (task ``t14`` of the D5 plan): its own credential, its own route.

A relayed event reaches Gwen through one route, ``POST /api/inlet/event``, on a
credential that is the inlet's alone: the install secret does not open it and it
opens nothing else. The route validates the request and hands the event to an
injected control; the store behind that control (another task) owns the duplicate
rule, so a fake control that deduplicates stands in for it here and the tests prove
the route's side: the event reaches the control, and what the control says comes back.

Credentials are built at run time from parts, so no literal in this file looks like one.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import stat
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest

from embodiment.http import guard as g
from embodiment.http import server as s

INSTALL = "-".join(("install", "x" * 6, "k3y"))
INLET = "-".join(("inlet", "y" * 6, "k3y"))
WRONG = "-".join(("wrong", "z" * 6, "k3y"))
LOCAL_HOST = "127.0.0.1:8823"
JSON_TYPE = "application/json"
STATUS_ROUTE = "/api/status"


def bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def request_headers(**extra: str) -> dict[str, str]:
    return {"Host": LOCAL_HOST, **extra}


def make_guard(**kwargs: Any) -> g.Guard:
    config: dict[str, Any] = {"install_secret": INSTALL, "inlet_credential": INLET}
    on_degrade = kwargs.pop("on_degrade", None)
    config.update(kwargs)
    return g.Guard(g.GuardConfig(**config), on_degrade=on_degrade)


def event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "evt-0001",
        "source": "culture-rules://workflow",
        "type": "workflow.finished",
        "text": "the nightly workflow finished",
    }
    base.update(overrides)
    return base


# ── the guard: whose credential opens what ───────────────────────────────────


class TestTheGuardOnTheInlet:
    def test_the_inlet_credential_opens_the_inlet(self) -> None:
        decision = make_guard().check("POST", g.INLET_ROUTE, request_headers(**bearer(INLET)))
        assert decision.allowed
        assert decision.admitted_by == g.ADMITTED_BY_INLET

    def test_a_query_string_is_not_part_of_the_route(self) -> None:
        path = g.INLET_ROUTE + "?x=1"
        decision = make_guard().check("POST", path, request_headers(**bearer(INLET)))
        assert decision.allowed

    def test_the_install_secret_is_refused_there(self) -> None:
        decision = make_guard().check("POST", g.INLET_ROUTE, request_headers(**bearer(INSTALL)))
        assert not decision.allowed
        assert decision.status == 401
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE

    @pytest.mark.parametrize("headers", [{}, bearer(WRONG), {"Authorization": INLET}])
    def test_a_missing_or_wrong_credential_is_a_401(self, headers: dict[str, str]) -> None:
        decision = make_guard().check("POST", g.INLET_ROUTE, request_headers(**headers))
        assert decision.status == 401
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE

    def test_the_credential_in_a_cookie_is_refused(self) -> None:
        cookie = {"Cookie": f"{g.SECRET_COOKIE_NAME}={INLET}", "Sec-Fetch-Site": "same-origin"}
        decision = make_guard().check("POST", g.INLET_ROUTE, request_headers(**cookie))
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE

    def test_a_non_ascii_credential_is_a_refusal_not_a_crash(self) -> None:
        decision = make_guard().check("POST", g.INLET_ROUTE, request_headers(**bearer("é" * 20)))
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE

    def test_an_inlet_with_no_credential_configured_is_closed(self) -> None:
        guard = make_guard(inlet_credential="")
        decision = guard.check("POST", g.INLET_ROUTE, request_headers(**bearer(INSTALL)))
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE
        empty = guard.check("POST", g.INLET_ROUTE, request_headers(Authorization="Bearer "))
        assert empty.code == g.REFUSED_INLET_CREDENTIAL_CODE

    def test_a_credential_equal_to_the_install_secret_closes_the_inlet(self) -> None:
        seen: list[str] = []
        guard = make_guard(inlet_credential=INSTALL, on_degrade=lambda c, r: seen.append(c))
        decision = guard.check("POST", g.INLET_ROUTE, request_headers(**bearer(INSTALL)))
        assert decision.code == g.REFUSED_INLET_CREDENTIAL_CODE
        assert seen == [g.INLET_CREDENTIAL_SHARED_CODE]

    @pytest.mark.parametrize(
        "route", [STATUS_ROUTE, "/api/events", "/api/chat", "/api/voice/start", "/api/inlet"]
    )
    def test_the_inlet_credential_opens_no_other_route(self, route: str) -> None:
        method = "GET" if route in (STATUS_ROUTE, "/api/events") else "POST"
        decision = make_guard().check(method, route, request_headers(**bearer(INLET)))
        assert not decision.allowed
        assert decision.code == g.REFUSED_SECRET_CODE

    def test_the_inlet_credential_does_not_open_a_look_alike_path(self) -> None:
        decision = make_guard().check("POST", g.INLET_ROUTE + "/", request_headers(**bearer(INLET)))
        assert not decision.allowed

    def test_the_install_secret_still_opens_the_other_routes(self) -> None:
        decision = make_guard().check("POST", "/api/chat", request_headers(**bearer(INSTALL)))
        assert decision.allowed

    def test_the_public_hostname_does_not_serve_the_inlet(self) -> None:
        guard = make_guard(public_hostname="gwen.example.test")
        headers = {"Host": "gwen.example.test", **bearer(INLET)}
        decision = guard.check("POST", g.INLET_ROUTE, headers)
        assert decision.status == 403
        assert decision.code == g.REFUSED_INLET_HOST_CODE

    def test_a_foreign_host_is_refused_before_the_credential_is_read(self) -> None:
        headers = {"Host": "rebind.example.test", **bearer(INLET)}
        decision = make_guard().check("POST", g.INLET_ROUTE, headers)
        assert decision.code == g.REFUSED_HOST_CODE

    def test_a_refusal_never_echoes_the_credential(self) -> None:
        decision = make_guard().check("POST", g.INLET_ROUTE, request_headers(**bearer(WRONG)))
        assert WRONG not in repr(decision)
        assert INLET not in repr(decision)


# ── the credential's file ────────────────────────────────────────────────────


class TestTheCredentialFile:
    def test_it_is_its_own_file_of_mode_0600(self, tmp_path: Path) -> None:
        found = g.load_or_create_inlet_credential(tmp_path / "state")
        assert found.path == tmp_path / "state" / g.INLET_CREDENTIAL_FILENAME
        assert stat.S_IMODE(os.stat(found.path).st_mode) == 0o600
        assert found.persisted

    def test_it_is_created_with_the_inlets_own_code(self, tmp_path: Path) -> None:
        found = g.load_or_create_inlet_credential(tmp_path)
        assert found.code == g.INLET_CREDENTIAL_CREATED_CODE
        assert "install" not in found.detail

    def test_it_is_not_the_install_secret_nor_its_file(self, tmp_path: Path) -> None:
        install = g.load_or_create_install_secret(tmp_path)
        inlet = g.load_or_create_inlet_credential(tmp_path)
        assert inlet.secret != install.secret
        assert inlet.path != install.path

    def test_the_second_read_returns_the_same_credential(self, tmp_path: Path) -> None:
        first = g.load_or_create_inlet_credential(tmp_path)
        second = g.load_or_create_inlet_credential(tmp_path)
        assert second.secret == first.secret
        assert not second.created

    def test_a_loose_file_is_tightened_and_says_so_in_the_inlets_code(self, tmp_path: Path) -> None:
        first = g.load_or_create_inlet_credential(tmp_path)
        os.chmod(first.path, 0o644)
        again = g.load_or_create_inlet_credential(tmp_path)
        assert again.code == g.INLET_CREDENTIAL_TIGHTENED_CODE
        assert stat.S_IMODE(os.stat(first.path).st_mode) == 0o600

    def test_no_state_directory_is_an_in_memory_credential_with_a_code(self) -> None:
        found = g.load_or_create_inlet_credential(None)
        assert not found.persisted
        assert found.code == g.INLET_CREDENTIAL_UNPERSISTED_CODE

    def test_a_symlinked_file_is_never_followed(self, tmp_path: Path) -> None:
        target = tmp_path / "elsewhere"
        target.write_text("t" * 40, encoding="utf-8")
        os.symlink(target, tmp_path / g.INLET_CREDENTIAL_FILENAME)
        found = g.load_or_create_inlet_credential(tmp_path)
        assert found.code == g.INLET_CREDENTIAL_UNREADABLE_CODE
        assert found.secret != "t" * 40

    def test_the_status_dict_carries_no_credential(self, tmp_path: Path) -> None:
        found = g.load_or_create_inlet_credential(tmp_path)
        assert found.secret not in json.dumps(found.to_dict())


# ── the route, over a real socket ────────────────────────────────────────────


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class FakeStore:
    """A control that deduplicates on the event's id, as the store behind it will."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stored: dict[str, dict[str, Any]] = {}

    def __call__(self, incoming: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(incoming)
        if incoming["id"] in self.stored:
            return {"ok": True, "outcome": "duplicate"}
        self.stored[incoming["id"]] = incoming
        return {"ok": True, "outcome": "accepted"}


class Rig:
    def __init__(self, server: s.DashboardServer, port: int) -> None:
        self.server = server
        self.port = port

    def send(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        *,
        credential: Optional[str] = INLET,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, dict[str, Any]]:
        sent = {"Host": f"127.0.0.1:{self.port}", "Content-Type": JSON_TYPE}
        if credential is not None:
            sent.update(bearer(credential))
        sent.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            raw = response.read()
        finally:
            conn.close()
        return response.status, json.loads(raw) if raw else {}

    def post_event(self, payload: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        return self.send("POST", s.INLET_ROUTE, json.dumps(payload).encode(), **kwargs)


def start(controls: s.Controls, **overrides: Any) -> Rig:
    port = free_port()
    guard = g.Guard(g.GuardConfig(install_secret=INSTALL, inlet_credential=INLET))
    config = s.ServerConfig(bind="127.0.0.1", port=port, dist_dir=None, **overrides)
    server = s.DashboardServer(config=config, guard=guard, controls=controls)
    server.start()
    return Rig(server, port)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def rig(store: FakeStore) -> Iterator[Rig]:
    built = start(s.Controls(event_inlet=store))
    try:
        yield built
    finally:
        built.server.shutdown(2.0)


class TestTheRoute:
    def test_a_new_event_is_passed_on_and_answered_2xx(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.post_event(event())
        assert status == 200
        assert body["outcome"] == "accepted"
        assert body["id"] == "evt-0001"
        assert list(store.stored) == ["evt-0001"]

    def test_the_same_id_again_is_2xx_and_stores_nothing_more(
        self, rig: Rig, store: FakeStore
    ) -> None:
        rig.post_event(event())
        status, body = rig.post_event(event(text="a retry carrying other words"))
        assert status == 200
        assert body["outcome"] == "duplicate"
        assert len(store.stored) == 1
        assert store.stored["evt-0001"]["text"] == "the nightly workflow finished"

    def test_two_ids_are_two_arrivals(self, rig: Rig, store: FakeStore) -> None:
        rig.post_event(event())
        rig.post_event(event(id="evt-0002"))
        assert sorted(store.stored) == ["evt-0001", "evt-0002"]

    def test_the_optional_fields_reach_the_control(self, rig: Rig, store: FakeStore) -> None:
        extra = {"level": "warning", "time": 1765600000.5, "run_id": "run_1", "conversation": "c1"}
        rig.post_event(event(**extra))
        assert store.calls[0] == event(**extra)

    def test_a_field_the_route_does_not_know_is_not_passed_on(
        self, rig: Rig, store: FakeStore
    ) -> None:
        rig.post_event(event(via="typed", operator_words="remember this"))
        assert store.calls[0] == event()

    def test_the_control_may_refuse_with_its_own_code_and_status(self) -> None:
        refused = {"ok": False, "code": "inlet-capped", "http_status": 429}
        built = start(s.Controls(event_inlet=lambda incoming: refused))
        try:
            status, body = built.post_event(event())
        finally:
            built.server.shutdown(2.0)
        assert status == 429
        assert body["code"] == "inlet-capped"

    def test_a_control_that_raises_is_the_declared_500_not_a_traceback(self) -> None:
        def broken(incoming: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("boom")

        built = start(s.Controls(event_inlet=broken))
        try:
            status, body = built.post_event(event())
        finally:
            built.server.shutdown(2.0)
        assert status == 500
        assert body["code"] == s.CONTROL_FAILED_CODE

    def test_an_unbound_inlet_answers_503(self) -> None:
        built = start(s.Controls())
        try:
            status, body = built.post_event(event())
        finally:
            built.server.shutdown(2.0)
        assert status == 503
        assert body["code"] == s.CONTROL_UNBOUND_CODE

    def test_only_post_reaches_the_control(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.send("GET", s.INLET_ROUTE)
        assert status == 405
        assert body["code"] == "http-method-not-allowed"
        assert store.calls == []


class TestRefusalsStoreNothing:
    def test_no_credential_is_a_401(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.post_event(event(), credential=None)
        assert status == 401
        assert body["code"] == g.REFUSED_INLET_CREDENTIAL_CODE
        assert store.calls == []

    def test_a_wrong_credential_is_a_401(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.post_event(event(), credential=WRONG)
        assert status == 401
        assert body["code"] == g.REFUSED_INLET_CREDENTIAL_CODE
        assert store.calls == []

    def test_the_install_secret_is_a_401_here(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.post_event(event(), credential=INSTALL)
        assert status == 401
        assert body["code"] == g.REFUSED_INLET_CREDENTIAL_CODE
        assert store.calls == []

    def test_the_inlet_credential_opens_no_other_route(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.send("GET", STATUS_ROUTE)
        assert status == 401
        assert body["code"] == g.REFUSED_SECRET_CODE
        chat_status, chat_body = rig.send("POST", "/api/chat", b'{"message": "hi"}')
        assert chat_status == 401
        assert chat_body["code"] == g.REFUSED_SECRET_CODE
        assert store.calls == []

    def test_the_credential_is_in_no_answer(self, rig: Rig) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
        try:
            conn.request(
                "POST", s.INLET_ROUTE, body=b"{}", headers={"Host": f"127.0.0.1:{rig.port}"}
            )
            raw = conn.getresponse().read().decode()
        finally:
            conn.close()
        assert INLET not in raw
        assert INSTALL not in raw


class TestTheSizeLimit:
    def test_a_body_over_the_limit_is_413_on_the_declared_code(
        self, rig: Rig, store: FakeStore
    ) -> None:
        big = event(text="x" * s.INLET_BODY_MAX_BYTES)
        status, body = rig.post_event(big)
        assert status == 413
        assert body["code"] == s.BODY_TOO_LARGE_CODE
        assert store.calls == []

    def test_the_limit_is_the_configured_one(self, store: FakeStore) -> None:
        built = start(s.Controls(event_inlet=store), inlet_body_max_bytes=64)
        try:
            status, body = built.post_event(event())
        finally:
            built.server.shutdown(2.0)
        assert status == 413
        assert body["code"] == s.BODY_TOO_LARGE_CODE

    def test_a_body_of_the_largest_text_is_inside_the_limit(
        self, rig: Rig, store: FakeStore
    ) -> None:
        status, _ = rig.post_event(event(text="é" * s.INLET_TEXT_MAX_CHARS))
        assert status == 200
        assert len(store.calls) == 1

    def test_a_text_over_its_character_bound_is_refused(self, rig: Rig, store: FakeStore) -> None:
        status, body = rig.post_event(event(text="x" * (s.INLET_TEXT_MAX_CHARS + 1)))
        assert status == 400
        assert body["code"] == s.INLET_BAD_EVENT_CODE
        assert store.calls == []

    def test_a_body_with_no_content_length_is_411(self, rig: Rig, store: FakeStore) -> None:
        conn = socket.create_connection(("127.0.0.1", rig.port), timeout=5)
        try:
            head = (
                f"POST {s.INLET_ROUTE} HTTP/1.1\r\nHost: 127.0.0.1:{rig.port}\r\n"
                f"Authorization: Bearer {INLET}\r\nTransfer-Encoding: chunked\r\n\r\n"
            )
            conn.sendall(head.encode())
            answer = conn.recv(4096).decode()
        finally:
            conn.close()
        assert " 411 " in answer.splitlines()[0]
        assert store.calls == []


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
