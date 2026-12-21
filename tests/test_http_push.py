"""The push routes over HTTP, the worker and manifest as the server serves them, and the
daemon's wiring (D5 t24; c47, h35). A fake sender stands in for the push service."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

from embodiment.daemon.push_relay import push_controls
from embodiment.http import push_routes as pr
from embodiment.http import server as s
from embodiment.push.service import PushService
from tests._http_server_support import Harness, build
from tests._push_support import subscription
from tests.test_http_push_fakes import FakeSender

JSON = {"Content-Type": "application/json"}
SUBJECT = "https://gwen.example.test"
SW = "/sw.js"
MANIFEST = "/manifest.webmanifest"
ROUTES = [
    ("GET", pr.PUSH_KEY_ROUTE, None),
    ("POST", pr.PUSH_SUBSCRIBE_ROUTE, {"endpoint": "x"}),
    ("POST", pr.PUSH_UNSUBSCRIBE_ROUTE, {"endpoint": "x"}),
]


class Rig:
    def __init__(self, tmp_path: Path, bound: bool = True, dist: Path | None = None) -> None:
        self.sender = FakeSender()
        self.service = PushService.open(tmp_path / "state", SUBJECT, self.sender)
        controls = s.Controls(**push_controls(self.service if bound else None))
        self.built: Harness = build(controls=controls, dist_dir=dist)
        self.bodies: list[str] = []

    def call(
        self, method: str, path: str, payload: Any = None, auth: bool = True
    ) -> tuple[int, Any]:
        body = None if payload is None else json.dumps(payload).encode()
        hdrs = self.built.headers() if auth else {}
        if body is not None:
            hdrs = {**hdrs, **JSON}
        status, raw = self.built.request(method, path, body=body, hdrs=hdrs)
        self.bodies.append(raw.decode())
        return status, json.loads(raw) if raw else None

    def raw_get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.built.port, timeout=5)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{self.built.port}"})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = Rig(tmp_path)
    try:
        yield made
    finally:
        made.built.server.shutdown(2.0)


class TestGuarded:
    @pytest.mark.parametrize(("method", "path", "payload"), ROUTES)
    def test_a_request_without_the_install_secret_is_a_401(
        self, rig: Rig, method: str, path: str, payload: Any
    ) -> None:
        assert rig.call(method, path, payload, auth=False)[0] == 401

    @pytest.mark.parametrize(("method", "path", "payload"), ROUTES)
    def test_nothing_is_stored_without_the_secret(
        self, rig: Rig, method: str, path: str, payload: Any
    ) -> None:
        rig.call(method, path, subscription("one"), auth=False)
        assert rig.service.subscriptions.all() == []


class TestUnbound:
    @pytest.mark.parametrize(("method", "path", "payload"), ROUTES)
    def test_without_push_every_route_says_it_is_not_configured(
        self, tmp_path: Path, method: str, path: str, payload: Any
    ) -> None:
        made = Rig(tmp_path, bound=False)
        try:
            status, body = made.call(method, path, payload)
            assert status == 503
            assert body["code"] == pr.PUSH_NOT_CONFIGURED_CODE
        finally:
            made.built.server.shutdown(2.0)


class TestTheRoutes:
    def test_the_key_route_answers_the_public_key(self, rig: Rig) -> None:
        status, body = rig.call("GET", pr.PUSH_KEY_ROUTE)
        assert status == 200
        assert body["public_key"] == rig.service.public_key()

    def test_subscribe_stores_the_subscription_and_says_ok(self, rig: Rig) -> None:
        status, body = rig.call("POST", pr.PUSH_SUBSCRIBE_ROUTE, subscription("one"))
        assert status == 200
        assert body["ok"] is True
        assert len(rig.service.subscriptions.all()) == 1

    def test_the_answer_never_holds_the_endpoint(self, rig: Rig) -> None:
        sub = subscription("one")
        rig.call("POST", pr.PUSH_SUBSCRIBE_ROUTE, sub)
        assert all(sub["endpoint"] not in text for text in rig.bodies)

    def test_a_refused_subscription_is_a_400_with_a_code(self, rig: Rig) -> None:
        status, body = rig.call("POST", pr.PUSH_SUBSCRIBE_ROUTE, {"endpoint": "http://a.test/"})
        assert status == 400
        assert body["code"].startswith("push-refused")

    def test_unsubscribe_removes_it(self, rig: Rig) -> None:
        sub = subscription("one")
        rig.call("POST", pr.PUSH_SUBSCRIBE_ROUTE, sub)
        status, body = rig.call("POST", pr.PUSH_UNSUBSCRIBE_ROUTE, {"endpoint": sub["endpoint"]})
        assert (status, body["removed"]) == (200, True)
        assert rig.service.subscriptions.all() == []

    def test_unsubscribe_without_an_endpoint_is_a_400(self, rig: Rig) -> None:
        assert rig.call("POST", pr.PUSH_UNSUBSCRIBE_ROUTE, {})[0] == 400

    def test_a_body_that_is_not_an_object_is_a_400(self, rig: Rig) -> None:
        assert rig.call("POST", pr.PUSH_SUBSCRIBE_ROUTE, ["x"])[0] == 400

    @pytest.mark.parametrize(
        ("method", "path"), [("POST", pr.PUSH_KEY_ROUTE), ("GET", pr.PUSH_SUBSCRIBE_ROUTE)]
    )
    def test_the_wrong_method_is_a_405(self, rig: Rig, method: str, path: str) -> None:
        assert rig.call(method, path, {} if method == "POST" else None)[0] == 405

    def test_an_unknown_push_route_is_a_404(self, rig: Rig) -> None:
        assert rig.call("GET", "/api/push/send")[0] == 404


class TestTheWorkerAndTheManifestAreServed:
    @pytest.fixture
    def served(self, tmp_path: Path) -> Iterator[Rig]:
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
        (dist / "sw.js").write_text("self.addEventListener('push',()=>{})", encoding="utf-8")
        (dist / "manifest.webmanifest").write_text('{"name":"Gwen"}', encoding="utf-8")
        made = Rig(tmp_path / "p", dist=dist)
        try:
            yield made
        finally:
            made.built.server.shutdown(2.0)

    def test_the_worker_is_javascript_and_never_cached(self, served: Rig) -> None:
        status, headers, _ = served.raw_get(SW)
        assert status == 200
        assert headers["Content-Type"].startswith("text/javascript")
        assert headers["Cache-Control"] == "no-store"

    def test_the_manifest_has_the_manifest_type(self, served: Rig) -> None:
        status, headers, _ = served.raw_get(MANIFEST)
        assert status == 200
        assert headers["Content-Type"].startswith("application/manifest+json")

    def test_neither_needs_the_secret(self, served: Rig) -> None:
        # The browser fetches both itself: the page's own credentials are not on that request.
        assert served.raw_get(SW)[0] == 200
        assert served.raw_get(MANIFEST)[0] == 200
