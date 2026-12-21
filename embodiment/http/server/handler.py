"""The dashboard server's request handler, assembled from the route-family mixins."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler

from embodiment.http import arrival_default_routes as default_routes_module
from embodiment.http import push_routes as push_routes_module
from embodiment.http import run_routes as run_routes_module
from embodiment.http.server.ear import _HandlerEar
from embodiment.http.server.handler_base import _HandlerBase
from embodiment.http.server.handler_control import _HandlerControl
from embodiment.http.server.handler_library import _HandlerLibrary
from embodiment.http.server.handler_stream import _HandlerStream
from embodiment.http.server.handler_text import _HandlerText


class _Handler(
    run_routes_module.RunRoutes,
    push_routes_module.PushRoutes,
    default_routes_module.ArrivalDefaultRoutes,
    _HandlerBase,
    _HandlerControl,
    _HandlerLibrary,
    _HandlerText,
    _HandlerStream,
    _HandlerEar,
    BaseHTTPRequestHandler,
):
    """One request. Every path through here answers or closes; none raises."""

    protocol_version = "HTTP/1.1"
    server_version = "embodiment"
    sys_version = ""

    def do_GET(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802  # stdlib hook
        self._dispatch("DELETE")
