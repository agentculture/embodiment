"""Part of the `test_http_server` tests (split by theme; helpers in `_http_server_support`)."""

from __future__ import annotations

import json
import socket
import time
from pathlib import Path

import pytest

from embodiment.bus import Bus
from embodiment.http import guard as g
from embodiment.http import server as s
from embodiment.http.server import app as server_app
from tests import _http_server_support as _support
from tests._http_server_support import MARKER_SECRET, Harness, build, free_port, read_until

dist = _support.dist
harness = _support.harness


class TestTheRealEventSourceRequest:
    """Round 2: the exact request Chrome issues for the dashboard's stream.

    Reproduced end-to-end by the integrator against t17's build — cookie, no
    ``Origin``, ``Sec-Fetch-Site: same-origin`` — and refused 403 on every
    reconnect by the first version of the CSRF rule. Driven here as a raw
    socket rather than through ``http.client`` so the header set is exactly
    the browser's and nothing is added on the way out.
    """

    def _raw(self, port: int, headers: list[str], *, seconds: float = 1.5) -> str:
        request = "GET /api/events HTTP/1.1\r\n" + "".join(f"{h}\r\n" for h in headers) + "\r\n"
        sock = socket.create_connection(("127.0.0.1", port), timeout=3)
        try:
            sock.sendall(request.encode())
            sock.settimeout(seconds)
            chunks = []
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                try:
                    data = sock.recv(65536)
                except (TimeoutError, OSError):
                    break
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks).decode("utf-8", "replace")
        finally:
            sock.close()

    def _chrome(self, port: int, site: str = "same-origin") -> list[str]:
        return [
            f"Host: 127.0.0.1:{port}",
            "Accept: text/event-stream",
            f"Cookie: {g.SECRET_COOKIE_NAME}={MARKER_SECRET}",
            f"Sec-Fetch-Site: {site}",
            "Sec-Fetch-Mode: cors",
            "Sec-Fetch-Dest: empty",
        ]

    def test_chromes_same_origin_eventsource_is_served(self) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            answer = self._raw(built.port, self._chrome(built.port))
            assert "200 OK" in answer.split("\r\n", 1)[0], answer.split("\r\n", 1)[0]
            assert "text/event-stream" in answer
            assert ": stream open" in answer
            status = built.server.status()
            assert status["streams_started"] == 1
            assert g.REFUSED_COOKIE_WITHOUT_ORIGIN_CODE not in status["refusals_by_code"]
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    @pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
    def test_a_cross_context_eventsource_is_still_refused(self, site: str) -> None:
        bus = Bus()
        built = build(bus=bus)
        try:
            answer = self._raw(built.port, self._chrome(built.port, site))
            assert "403 Forbidden" in answer.split("\r\n", 1)[0]
            assert g.REFUSED_COOKIE_WITHOUT_ORIGIN_CODE in answer
            assert built.server.status()["streams_started"] == 0
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    def test_a_cookie_with_no_metadata_at_all_is_still_refused(self) -> None:
        built = build()
        try:
            answer = self._raw(
                built.port,
                [
                    f"Host: 127.0.0.1:{built.port}",
                    f"Cookie: {g.SECRET_COOKIE_NAME}={MARKER_SECRET}",
                ],
            )
            assert "403 Forbidden" in answer.split("\r\n", 1)[0]
        finally:
            built.server.shutdown(2.0)


class TestTheDefaultDistDirInBothLayouts:
    """Round 3, found by installing the real wheel rather than by a test.

    The dashboard ships INSIDE the package (t19, hatch force-include), so the
    built tree sits at two different depths depending on how embodiment got
    onto the machine:

    * installed — ``<site-packages>/embodiment/web/dist``, one level up from
      ``embodiment/http/``;
    * dev checkout — ``<repo>/web/dist``, two levels up, beside the package
      rather than inside it.

    The first version only knew the dev depth, so an installed wheel resolved
    ``<site-packages>/web/dist``, which does not exist, and every install
    reported a no-dashboard state while the dashboard was sitting right
    there. Both are probed now, installed first, and the dev path is the
    answer when neither exists so the recorded state still names somewhere a
    human would look.
    """

    @staticmethod
    def _layout(root: Path, *, package_relative: bool, build: bool) -> Path:
        """A fake tree, and the ``__file__`` this module would have in it."""
        module = root / "embodiment" / "http" / "server" / "app.py"
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text("# a stand-in for this module\n", encoding="utf-8")
        dist = (root / "embodiment" if package_relative else root) / "web" / "dist"
        if build:
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "index.html").write_text("<!doctype html>built", encoding="utf-8")
        return module

    def test_an_installed_wheel_finds_the_dashboard_inside_the_package(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = self._layout(tmp_path / "site-packages", package_relative=True, build=True)
        monkeypatch.setattr(server_app, "__file__", str(module))
        found = s.default_dist_dir()
        assert (found / "index.html").is_file()
        assert found == tmp_path / "site-packages" / "embodiment" / "web" / "dist"

    def test_a_dev_checkout_still_finds_the_dashboard_beside_the_package(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = self._layout(tmp_path / "repo", package_relative=False, build=True)
        monkeypatch.setattr(server_app, "__file__", str(module))
        found = s.default_dist_dir()
        assert (found / "index.html").is_file()
        assert found == tmp_path / "repo" / "web" / "dist"

    def test_with_no_build_anywhere_it_names_the_dev_tree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = self._layout(tmp_path / "repo", package_relative=False, build=False)
        monkeypatch.setattr(server_app, "__file__", str(module))
        assert s.default_dist_dir() == tmp_path / "repo" / "web" / "dist"

    def test_a_directory_without_an_index_is_not_a_build(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An empty ``web/dist`` left by a failed build is not a dashboard."""
        module = self._layout(tmp_path / "site-packages", package_relative=True, build=False)
        (tmp_path / "site-packages" / "embodiment" / "web" / "dist").mkdir(parents=True)
        monkeypatch.setattr(server_app, "__file__", str(module))
        assert s.default_dist_dir() == tmp_path / "site-packages" / "web" / "dist"

    def test_the_installed_layout_wins_when_both_are_built(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = self._layout(tmp_path / "root", package_relative=True, build=True)
        self._layout(tmp_path / "root", package_relative=False, build=True)
        monkeypatch.setattr(server_app, "__file__", str(module))
        assert s.default_dist_dir() == tmp_path / "root" / "embodiment" / "web" / "dist"

    def test_the_real_module_resolves_without_monkeypatching(self) -> None:
        found = s.default_dist_dir()
        assert found.name == "dist"
        assert found.parent.name == "web"
        assert found.is_absolute()

    def test_a_server_with_no_dist_dir_uses_the_resolved_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The resolution is what an unconfigured DashboardServer actually serves."""
        module = self._layout(tmp_path / "site-packages", package_relative=True, build=True)
        monkeypatch.setattr(server_app, "__file__", str(module))
        port = free_port()
        server = s.DashboardServer(
            config=s.ServerConfig(bind="127.0.0.1", port=port, dist_dir=None),
            guard=g.Guard(g.GuardConfig(install_secret=MARKER_SECRET)),
        )
        server.start()
        built = Harness(server, port)
        try:
            status, body = built.request("GET", "/", hdrs=built.headers())
            assert status == 200
            assert b"built" in body
            assert server.status()["dashboard"] == "present"
        finally:
            server.shutdown(2.0)


class TestTheRedactFilterMatchesTheEncodedForm:
    """Round 3 review: the filter compared the RAW secret against the JSON.

    A secret containing ``"`` or ``\\`` is escaped inside ``event.to_json()``,
    so the raw substring never appeared and the event was streamed. The filter
    now checks the JSON-escaped form as well.
    """

    AWKWARD = 'he"llo\\x'

    def test_a_quote_and_backslash_bearing_key_is_dropped(self) -> None:
        bus = Bus()
        built = build(bus=bus, redact=(self.AWKWARD,))
        try:
            conn, response = built.open_stream()
            bus.publish("state", {"component": self.AWKWARD, "status": "leaking"})
            bus.publish("state", {"component": "voice", "status": "listening"})
            captured = read_until(response, "listening", seconds=3.0)
            response.close()
            conn.close()
            assert "listening" in captured
            assert self.AWKWARD not in captured
            assert 'he\\"llo' not in captured
            assert json.dumps(self.AWKWARD)[1:-1] not in captured
            status = built.server.status()
            assert status["degradation_counts"][s.SECRET_IN_STREAM_CODE] == 1
            assert status["events_dropped_for_secret"] == 1
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)

    @pytest.mark.parametrize(
        "secret",
        ['a"b', "a\\b", "a\nb", "a\tb", 'quote"and\\slash', "unicode sep", "plain-key"],
    )
    def test_every_awkward_secret_shape_is_caught(self, secret: str) -> None:
        bus = Bus()
        built = build(bus=bus, redact=(secret,))
        try:
            conn, response = built.open_stream()
            bus.publish("state", {"component": f"x{secret}y", "status": "leaking"})
            bus.publish("state", {"component": "voice", "status": "listening"})
            captured = read_until(response, "listening", seconds=3.0)
            response.close()
            conn.close()
            assert secret not in captured
            assert json.dumps(secret)[1:-1] not in captured
            assert built.server.status()["events_dropped_for_secret"] == 1
        finally:
            built.server.shutdown(2.0)
            bus.close(1.0)
