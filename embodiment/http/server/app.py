"""The dashboard server: bind, start, stop (the lanes and counters are mixins)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.cli._errors import EXIT_ENV_ERROR, CliError
from embodiment.http import guard as guard_module
from embodiment.http.server.app_calls import _DashboardCalls
from embodiment.http.server.app_counters import _DashboardCounters
from embodiment.http.server.codes import STREAM_FAILED_CODE
from embodiment.http.server.handler import _Handler
from embodiment.http.server.limits import MAX_CONTROL_INFLIGHT, MAX_TEXT_INFLIGHT
from embodiment.http.server.types import (
    Controls,
    ServerCloseReport,
    ServerConfig,
    _Counters,
    _HttpServer,
    _Lane,
)
from embodiment.http.server.util import redaction_forms, resolve_bind
from embodiment.safe_reason import describe_exception


def default_dist_dir() -> Path:
    """Where the built dashboard is, in whichever layout this package is in.

    The dashboard ships **inside** the package (task ``t19``, a hatch
    force-include), so the build sits at two different depths depending on how
    embodiment arrived:

    * an installed wheel — ``<site-packages>/embodiment/web/dist``, two levels
      up from this module's own directory (``embodiment/http/server/``);
    * a dev checkout — ``<repo>/web/dist``, three levels up, beside the package
      rather than inside it.

    Both are probed, installed first, and a candidate counts only when its
    ``index.html`` exists: an empty ``web/dist`` left behind by a failed build
    is not a dashboard. When neither is built the **dev-tree** path is
    returned, so the recorded :data:`NO_DASHBOARD_CODE` state and
    ``status()['dist_dir']`` still name somewhere a human would look rather
    than a path that could never have existed.

    Found by installing the real wheel, not by a test: resolving only the dev
    depth meant every install reported no dashboard while the dashboard was
    sitting inside the package.
    """
    here = Path(__file__).resolve()
    installed = here.parents[2] / "web" / "dist"
    dev_tree = here.parents[3] / "web" / "dist"
    for candidate in (installed, dev_tree):
        if (candidate / "index.html").is_file():
            return candidate
    return dev_tree


def _default_dist_dir() -> Path:
    """The built dashboard's directory (this module's ``__file__`` locates it)."""
    return default_dist_dir()


class DashboardServer(_DashboardCalls, _DashboardCounters):
    """The HTTP surface. Constructed bound, started explicitly, stopped once.

    Construction binds the socket, so a port already in use or a refused bind
    address is a :class:`CliError` the CLI can render — before anything claims
    to be serving. Everything after that degrades and records instead.
    """

    def __init__(
        self,
        *,
        config: ServerConfig,
        guard: guard_module.Guard,
        bus: Any = None,
        controls: Optional[Controls] = None,
        on_degrade: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.config = config
        self.guard = guard
        self.bus = bus
        self.controls = controls or Controls()
        self._on_degrade = on_degrade

        self.dist_dir: Optional[Path] = (
            Path(config.dist_dir) if config.dist_dir is not None else _default_dist_dir()
        )

        #: Every literal spelling a configured secret can take in a streamed
        #: event, computed once. See :func:`redaction_forms`.
        self.redaction_forms = redaction_forms(config.redact)

        self._lock = threading.Lock()
        self._counters = _Counters()
        self.degradations: list[dict[str, str]] = []
        self.degradation_counts: dict[str, int] = {}
        self.degradations_dropped = 0
        self.hook_errors = 0

        self._streams_open = 0
        self._subscriptions: set[Any] = set()

        #: Control callables run here, never on the request thread, so a
        #: blocking one costs an abandoned pool task rather than a pinned
        #: connection. Bounded by ``control_workers`` and, for the abandoned
        #: ones, by :data:`MAX_CONTROL_INFLIGHT`.
        self._control_lane = _Lane(
            "control",
            ThreadPoolExecutor(
                max_workers=max(1, int(config.control_workers)),
                thread_name_prefix="embodiment-control",
            ),
            MAX_CONTROL_INFLIGHT,
        )
        #: The text routes' own pool (review round d6): a typed turn holds a
        #: worker for up to the chat bound, which must never be the mute's wait.
        self._text_lane = _Lane(
            "text",
            ThreadPoolExecutor(
                max_workers=max(1, int(config.text_workers)),
                thread_name_prefix="embodiment-text",
            ),
            MAX_TEXT_INFLIGHT,
        )

        self._stopping = threading.Event()
        self._closed = False
        self._close_lock = threading.Lock()
        self._serve_thread: Optional[threading.Thread] = None

        bind = resolve_bind(config.bind, bind_public=config.bind_public)
        try:
            self._httpd: Optional[_HttpServer] = _HttpServer(
                (bind, int(config.port)), _Handler, self
            )
        except OSError as exc:
            raise CliError(
                code=EXIT_ENV_ERROR,
                message=(
                    f"could not bind {bind}:{config.port} for the dashboard: "
                    f"{describe_exception(exc)}"
                ),
                remediation=("stop whatever is already listening there, or choose another port"),
            ) from exc

    @property
    def port(self) -> int:
        """The bound port — the real one, when ``port=0`` asked for any."""
        if self._httpd is None:
            return int(self.config.port)
        return int(self._httpd.server_address[1])

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    @property
    def closed(self) -> bool:
        return self._closed

    def start(self) -> None:
        """Serve in a background daemon thread. Idempotent; never raises."""
        with self._close_lock:
            if self._closed or self._httpd is None or self._serve_thread is not None:
                return
            thread = threading.Thread(target=self._serve, name="embodiment-http", daemon=True)
            self._serve_thread = thread
        thread.start()

    def serve_forever(self) -> None:
        """Serve on the calling thread until :meth:`shutdown`. Never raises."""
        self._serve()

    def _serve(self) -> None:
        httpd = self._httpd
        if httpd is None:
            return
        try:
            httpd.serve_forever(poll_interval=0.1)
        except Exception as exc:  # noqa: BLE001  # the accept loop dying must be visible
            self._degrade(
                "http-accept-loop-failed", f"the accept loop ended: {describe_exception(exc)}"
            )

    def shutdown(self, deadline: float = 2.0) -> ServerCloseReport:
        """Stop serving within *deadline*. Idempotent, never raises, reports.

        Order matters: the stop flag first (so a stream thread that wakes next
        exits rather than writing into a closing socket), then every live
        subscription closed (which wakes each stream out of its bounded
        ``get`` immediately rather than after one poll interval), then the
        accept loop, then the listening socket.
        """
        started = time.monotonic()
        with self._close_lock:
            if self._closed:
                return ServerCloseReport(
                    already_closed=True,
                    streams_closed=0,
                    serve_thread_stopped=True,
                    elapsed_s=time.monotonic() - started,
                )
            self._closed = True
            thread, self._serve_thread = self._serve_thread, None
            httpd, self._httpd = self._httpd, None
        self._stopping.set()

        with self._lock:
            subscriptions = list(self._subscriptions)
            self._subscriptions.clear()
        for subscription in subscriptions:
            try:
                subscription.close()
            except Exception as exc:  # noqa: BLE001  # a subscription that will not close is noted
                self._degrade(
                    STREAM_FAILED_CODE,
                    f"a stream subscription would not close: {describe_exception(exc)}",
                )

        with self._lock:
            unfinished = self._control_lane.inflight + self._text_lane.inflight
        for lane in (self._control_lane, self._text_lane):
            self._close_lane(lane)

        stopped = self._stop_accept_loop(httpd, thread, deadline, started)
        return ServerCloseReport(
            already_closed=False,
            streams_closed=len(subscriptions),
            serve_thread_stopped=stopped,
            elapsed_s=time.monotonic() - started,
            controls_unfinished=unfinished,
        )

    def _close_lane(self, lane: _Lane) -> None:
        try:
            # Never ``wait=True``: an abandoned control would hold shutdown for
            # as long as it likes, which is the defect this whole seam exists
            # to close. Queued-but-unstarted calls are cancelled; a running one
            # keeps its daemon thread and dies with the process.
            lane.pool.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:  # noqa: BLE001  # a pool that will not close is recorded
            self._degrade(
                "http-control-pool-close-failed",
                f"the {lane.name} pool would not close: {describe_exception(exc)}",
            )

    def _stop_accept_loop(
        self,
        httpd: Optional[_HttpServer],
        thread: Optional[threading.Thread],
        deadline: float,
        started: float,
    ) -> bool:
        """Bounded joins only. ``True`` when the serving thread really ended."""
        if httpd is None:
            return True

        def remaining() -> float:
            return max(0.05, deadline - (time.monotonic() - started))

        if thread is not None and thread is threading.current_thread():
            # shutdown() from inside a handler would deadlock on its own loop.
            httpd.__dict__["_BaseServer__shutdown_request"] = True
        else:
            stopper = threading.Thread(target=httpd.shutdown, daemon=True)
            stopper.start()
            stopper.join(remaining())
        try:
            httpd.server_close()
        except Exception as exc:  # noqa: BLE001  # a socket that will not close is recorded
            self._degrade(
                "http-socket-close-failed",
                f"the listening socket would not close: {describe_exception(exc)}",
            )
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(remaining())
        return not thread.is_alive()
