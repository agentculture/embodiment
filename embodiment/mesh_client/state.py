"""embodiment.mesh_client.state — the constructor, read side, recording and lifecycle of
:class:`embodiment.mesh_client.MeshClient`, as a mixin (split out of it;
``MeshClient`` inherits it, so every method keeps its name and behaviour).


"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Any, Callable, Optional

from embodiment.mesh_client.values import (
    _LEDGER_MAX,
    _NICK_RE,
    _SYSTEM_PREFIX,
    MeshCloseReport,
    MeshConfig,
    MeshDegradation,
    MeshMessage,
    _utc_now,
)
from embodiment.safe_reason import describe_exception


class _MeshState:
    """``__init__``, the read side, recording, ``start``, ``close``."""

    def __init__(
        self,
        config: MeshConfig,
        on_message: Optional[Callable[[MeshMessage], None]] = None,
    ) -> None:
        self._config = config
        self._on_message = on_message
        self._lock = threading.Lock()
        self._state = "off" if not config.enabled else "idle"
        self._ledger: deque[MeshDegradation] = deque(maxlen=_LEDGER_MAX)
        self._streak: set[str] = set()
        #: Codes recorded once per CLIENT: unlike the streak, a reconnect does not clear
        #: it, so a flapping link cannot refill the bounded ledger (review #2 of #122).
        self._once: set[str] = set()
        self._counts = {
            "connect_attempts": 0,
            "registrations": 0,
            "reconnects": 0,
            "sent": 0,
            "received": 0,
            "delivered": 0,
            "dropped_sends": 0,
            "presence_sent": 0,
        }
        self._presence = ("idle", _utc_now())
        self._presence_wake: Optional[asyncio.Event] = None
        #: "off" (no secret), "pending", "authenticated", "unavailable" or "refused".
        self._sasl = "pending" if config.sasl_secret else "off"
        self._sasl_phase = ""
        self._sasl_caps: list[str] = []
        #: Set by a ``421 PRESENCE``; reset on each new connection.
        self._presence_unsupported = False
        self._joined: set[str] = set()
        self._server_name = ""
        self._who_done: dict[str, frozenset[str]] = {}
        self._who_pending: dict[str, set[str]] = {}
        self._message_tags = False
        self._close_error = False
        self._close_budget = config.close_deadline
        self._allowed = {name.casefold(): name for name in config.channels}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop: Optional[asyncio.Event] = None
        self._outbox: Optional[asyncio.Queue[str]] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._closed = False

    # ── read side (any thread) ─────────────────────────────────────────────
    @property
    def config(self) -> MeshConfig:
        return self._config

    @property
    def degradations(self) -> tuple[MeshDegradation, ...]:
        with self._lock:
            return tuple(self._ledger)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def servers(self) -> tuple[str, ...]:
        """Servers visible on this connection: ``001``'s server plus each channel's ``WHO``."""
        with self._lock:
            if self._state != "registered":
                return ()
            names = {self._server_name} if self._server_name else set()
            for seen in self._who_done.values():
                names.update(seen)
            return tuple(sorted(names))

    def status(self) -> dict[str, Any]:
        servers = self.servers()
        with self._lock:
            return {
                "enabled": self._config.enabled,
                "state": self._state,
                "nick": self._config.nick,
                "server": f"{self._config.host}:{self._config.port}",
                "server_name": self._server_name,
                "channels": list(self._config.channels),
                "joined": sorted(self._joined),
                "servers": list(servers),
                "message_tags": self._message_tags,
                "presence": {"state": self._presence[0], "since": self._presence[1]},
                "sasl": self._sasl,
                "counts": dict(self._counts),
                "reconnect_bound": self._config.reconnect_bound,
                "liveness_bound": self._config.liveness_bound,
                "degradations": [d.to_dict() for d in self._ledger],
            }

    def __repr__(self) -> str:
        return f"MeshClient(nick={self._config.nick!r}, state={self.state!r})"

    # ── recording ──────────────────────────────────────────────────────────
    def _record(self, code: str, reason: str = "", *, streak: bool = False) -> None:
        with self._lock:
            if streak:
                if code in self._streak:
                    return
                self._streak.add(code)
            self._ledger.append(MeshDegradation(code, reason))

    def _record_once(self, code: str, reason: str = "") -> None:
        """Record *code* the first time this client sees it, never again."""
        with self._lock:
            if code in self._once:
                return
            self._once.add(code)
            self._ledger.append(MeshDegradation(code, reason))

    def _set_state(self, state: str) -> None:
        with self._lock:
            if self._state != "closed":
                self._state = state

    def _count(self, key: str, by: int = 1) -> None:
        with self._lock:
            self._counts[key] += by

    # ── lifecycle ──────────────────────────────────────────────────────────
    def start(self) -> None:
        """Start the loop thread. Idempotent; off, invalid config or a bad nick start nothing."""
        with self._lock:
            if self._thread is not None or self._closed or not self._config.enabled:
                return
        if self._config.error:
            self._record(self._config.error)
            self._set_state("off")
            return
        nick = self._config.nick
        if not _NICK_RE.match(nick) or nick.startswith(_SYSTEM_PREFIX):
            self._record("mesh-nick-invalid")
            self._set_state("off")
            return
        loop = asyncio.new_event_loop()
        stop = asyncio.Event()
        thread = threading.Thread(target=self._thread_main, name="embodiment-mesh", daemon=True)
        with self._lock:
            self._loop, self._stop, self._thread = loop, stop, thread
            self._state = "connecting"
        thread.start()

    def _thread_main(self) -> None:
        loop = self._loop
        assert loop is not None  # nosec B101 - set by start() before the thread runs
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._main())
        except Exception as exc:  # noqa: BLE001  # degrade, never raise
            self._record("mesh-loop-failed", describe_exception(exc))
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            except Exception as exc:  # noqa: BLE001  # teardown must not raise either
                self._record("mesh-teardown-failed", describe_exception(exc))

    def close(self, deadline: Optional[float] = None) -> MeshCloseReport:
        """Stop within *deadline* seconds (default ``close_deadline``). Never raises."""
        try:
            budget = self._config.close_deadline if deadline is None else max(0.0, deadline)
            with self._lock:
                self._closed = True
                thread, loop, stop = self._thread, self._loop, self._stop
                self._close_budget = budget
                if thread is not None:
                    self._state = "closed"
                dropped = self._counts["dropped_sends"]
            if thread is None:
                return MeshCloseReport(dropped_sends=dropped)
            if loop is not None and stop is not None:
                try:
                    loop.call_soon_threadsafe(stop.set)
                except RuntimeError:  # the loop is already closed: nothing to stop
                    pass
            thread.join(budget)
            exceeded = thread.is_alive()
            if exceeded:
                self._record("mesh-close-incomplete", "deadline exceeded")
            with self._lock:
                return MeshCloseReport(
                    deadline_exceeded=exceeded,
                    close_error=self._close_error,
                    dropped_sends=self._counts["dropped_sends"],
                )
        except Exception:  # noqa: BLE001  # close never raises
            return MeshCloseReport(close_error=True)
