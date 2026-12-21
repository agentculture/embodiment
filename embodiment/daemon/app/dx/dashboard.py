"""embodiment.daemon.app.dx.dashboard — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The dashboard and the rest of shutdown. Split out of :mod:`embodiment.daemon.app` to keep each
file under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon.app.codes import APP_HTTP_UNAVAILABLE, APP_TURN_FAILED, _describe, _safe_name
from embodiment.daemon.app.library import NEW_CONVERSATION_WAIT_S
from embodiment.daemon.app.status import _probe, drain_budget_for
from embodiment.daemon.history import ConversationHistory
from embodiment.daemon.state import SESSIONS_DIRNAME
from embodiment.http import server as server_module
from embodiment.runs import control as runs_control_module


class _DashboardMixin:
    """DaemonApp: the dashboard and the rest of shutdown."""

    # ── the dashboard ────────────────────────────────────────────────────

    def controls(self) -> server_module.Controls:
        """The control callables the dashboard server binds to, chat page included."""
        return server_module.Controls(
            start_voice=self._control_start_voice,
            stop_voice=self._control_stop_voice,
            new_conversation=self._control_new_conversation,
            personas=self._control_personas,
            persona_create=self._control_persona_create,
            persona_update=self._control_persona_update,
            persona_delete=self._control_persona_delete,
            models=self._control_models,
            conversation_settings=self._control_conversation_settings,
            todo_set=self._control_todo_set,
            set_mute=self._control_set_mute,
            status=self.status,
            chat=self._control_chat,
            chat_result=self._control_chat_result,
            speak=self._control_speak,
            clip=self._control_clip,
            # Unbound without a library: the routes answer 503 library-not-configured.
            library_list=self._library_list if self._library is not None else None,
            reading_list=self._reading_list if self._reader is not None else None,
            context_points=self._context_strip.read,
            reading_next=self._reader.next if self._reader is not None else None,
            reading_heard=self._reader.heard if self._reader is not None else None,
            reading_clear=self._reader.clear if self._reader is not None else None,
            library_get=self._library_get if self._library is not None else None,
            library_search=self._library_search if self._library is not None else None,
            # From the library's to-do items; without one it answers a declared code.
            todos=self._todos,
            # The history pane: the session logs, read only (operator, 2026-10-24).
            conversations=self._history().conversations,
            conversation=self._history().conversation,
            # The run routes and the arrivals read (D5 t16); the run routes none without the
            # runs lane, the arrivals read and "mark seen" whenever the store exists (S1).
            **runs_control_module.runs_controls(self._run_control),
            **runs_control_module.arrivals_controls(self._arrivals_control),
            **push_relay_module.push_controls(self._push.service if self._push else None),
            event_inlet=self._inlet.accept,
            **self._inlet.default_controls(),
            # Device voice (d8): unbound while the lane is off, so /api/ear stays a 404.
            device_ear=self._device_ear_control if self._config.device_voice else None,
        )

    def _history(self) -> ConversationHistory:
        """The past conversations, read from this state dir's session logs."""
        return ConversationHistory(
            Path(self._state.dir) / SESSIONS_DIRNAME, current=self._current_session_log
        )

    def _current_session_log(self) -> Optional[Path]:
        """The live session's log path, so the history pane can mark it; None without one."""
        with self._lock:
            session = self._session
        log = getattr(session, "transcript", None)
        path = getattr(log, "_path", None)  # the bounded log keeps its path private
        return Path(path) if path else None

    def _control_start_voice(self) -> dict[str, Any]:
        if self._ear_name is not None:
            return {"ear": self._ear_name, "handover": None}
        self._attach_default_ear()
        return {"ear": self._ear_name, "handover": None}

    def _control_stop_voice(self) -> dict[str, Any]:
        handover = self.detach_ear()
        return {"ear": self._ear_name, "handover": handover.to_dict()}

    def _control_new_conversation(self) -> dict[str, Any]:
        """``Controls.new_conversation``: end the live conversation and start afresh.

        Operator, 2026-10-24: there was no "new conversation". The live session is
        swapped out under the conversation lock (so no typed or spoken turn is half
        written into it), its summary is written in the background like a stop's,
        and it is settled at once -- indexed for search_conversations now, not after
        the 30-minute quiet period. The next turn opens a new session lazily.
        """
        # Inside the HTTP control's own deadline (review of PR #101): a wait past it
        # would answer "failed" to the page and then swap the session unseen.
        if not self._conversation.acquire(timeout=NEW_CONVERSATION_WAIT_S):
            return {"started": False, "ended": None, "reason": "busy"}
        try:
            with self._lock:
                old, self._session = self._session, None
                self._new_conversations += 1
        finally:
            self._conversation.release()
        ended = getattr(old, "session_id", None)
        if old is not None:
            with self._lock:
                if ended:
                    self._ended_conversations[ended] = time.time()
            closer = threading.Thread(
                target=self._close_one_session,
                args=(old, self._config.session_summary_deadline),
                name="embodiment-session-close",
                daemon=True,
            )
            with self._lock:
                self._session_closers = [t for t in self._session_closers if t.is_alive()]
                self._session_closers.append(closer)
            closer.start()
        self._settle_kick.set()
        return {"started": True, "ended": ended}

    def _control_set_mute(self, muted: bool) -> dict[str, Any]:
        return self.set_mute(muted)

    def _start_server(self) -> None:
        """Start the dashboard, if one was handed in.

        The server is constructed with ``controls=app.controls()`` (see
        :func:`main`) rather than bound here — :class:`DashboardServer` takes
        its controls at construction and has no rebinding seam.
        """
        server = self._server
        if server is None or not self._config.http_enabled:
            return
        try:
            server.start()
        except Exception as exc:  # noqa: BLE001  # no dashboard is a degradation, not a crash
            self._record(APP_HTTP_UNAVAILABLE, _describe(exc))

    def _stop_server(self, deadline: float) -> bool:
        server = self._server
        if server is None:
            return True
        try:
            server.shutdown(max(0.05, deadline))
        except Exception as exc:  # noqa: BLE001  # a server that will not stop is recorded
            self._record(APP_HTTP_UNAVAILABLE, f"shutdown: {_describe(exc)}")
            return False
        return True

    # ── the rest of shutdown ─────────────────────────────────────────────

    def _close_voice(self, deadline: float) -> bool:
        voice = self._voice
        if voice is None:
            return True
        self._fold_voice(voice)
        return self._safely(lambda: voice.close(max(0.05, deadline)), APP_TURN_FAILED, "voice")

    def _close_session(self, deadline: float) -> bool:
        """Close the session, which is where the end-of-session summary is written.

        The summary is attempted inside this step's share of the shutdown
        budget — a summariser is a model call, and a stop that waits on one
        without a bound is a stop that does not come back. Its ABSENCE is
        named rather than left to be inferred from a missing record:
        ``status()["memory"]["summary_skip_reason"]`` carries t11's own reason
        (``session-summary-not-provided`` when no summariser was wired at all,
        which is what a daemon built without a senses seam will report).
        """
        # An ended conversation's summary may still be running: it finishes before
        # memory closes, inside this step's share (review of PR #101).
        end = time.monotonic() + max(0.05, deadline)
        with self._lock:
            closers = list(self._session_closers)
        for closer in closers:
            closer.join(timeout=max(0.0, end - time.monotonic()))
        return self._close_one_session(self._session, max(0.05, end - time.monotonic()))

    def _close_one_session(self, session: Any, deadline: float) -> bool:
        """Close *session*, writing its summary inside *deadline*. Never raises."""
        if session is None:
            return True
        with self._lock:
            self._summary_attempted += 1
        try:
            report = session.close(self._scrubbing_summariser(), deadline=max(0.05, deadline))
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"session close: {_describe(exc)}")
            with self._lock:
                self._summary_skip_reason = "close-raised"
            return False
        landed = bool(getattr(report, "summary_landed", False))
        with self._lock:
            if landed:
                self._summary_written += 1
                self._summary_skip_reason = None
            else:
                self._summary_skip_reason = _safe_name(
                    getattr(report, "summary_skip_reason", None) or "unknown"
                )
        for degradation in getattr(report, "degradations", ()) or ():
            self._fold("session", degradation)
        return True

    def _close_memory(self, deadline: float) -> bool:
        try:
            report = self._memory.close(deadline=max(0.05, deadline))
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record("app-memory-close-failed", _describe(exc))
            return False
        for degradation in getattr(report, "degradations", ()) or ():
            self._fold("memory", degradation)
        return not getattr(report, "unconfirmed", ())

    def _close_bus(self, deadline: float) -> bool:
        try:
            self._bus.close(max(0.05, deadline))
        except Exception:  # noqa: BLE001  # the bus is closing; there is nowhere left to publish
            with self._lock:
                self._publish_errors += 1
            return False
        return True

    def _ingest_status(self) -> Optional[dict[str, Any]]:
        """The drain's own status (the inbox counts first) plus its worker's."""
        if self._drain is None:
            return None
        probed = _probe(self._drain) or {"unavailable": True}
        thread = self._drain_thread
        with self._lock:
            worker = {
                "running": bool(thread is not None and thread.is_alive()),
                "kicks": self._drain_kicks,
                "passes": self._drain_passes,
                "failures": self._drain_failures,
                "budget_s": drain_budget_for(self._config.poll_interval_s),
                "last_report": self._drain_last_report,
            }
        return {**probed, "worker": worker}

    def _log(self, event: str, **fields: Any) -> None:
        """One operational-log line. Never carries transcript text."""
        try:
            self._state.operational_log.write(event, **fields)
        except Exception:  # noqa: BLE001  # the log promises never to raise; count anyway
            with self._lock:
                self._ledger_errors += 1
