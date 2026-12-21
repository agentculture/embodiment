"""embodiment.daemon.app_dx_settle — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

Settled conversations. Split out of :mod:`embodiment.daemon.app` to keep each file under 400
lines: the methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from embodiment.daemon.app_codes import APP_BOOTSTRAP_DEGRADED, APP_TURN_FAILED, _describe
from embodiment.daemon.app_library import APP_CONVERSATIONS_INDEX_FAILED, SETTLE_CHECK_S
from embodiment.daemon.history import SETTLED_NAME, SettledLedger, settled
from embodiment.library import conversations as conversations_module


class _SettleMixin:
    """DaemonApp: settled conversations."""

    # ── settled conversations (deviation d7) ─────────────────────────────────

    def _start_settle_watch(self) -> None:
        """Announce each conversation once it has gone quiet. Never raises.

        Operator, 2026-10-24: export a conversation when it goes quiet, not on a
        schedule. Every :data:`SETTLE_CHECK_S` the watch lists the session logs and
        publishes one ``conversation`` event (id, last, turns -- never text) per
        conversation quiet for :data:`~embodiment.daemon.history.SETTLE_AFTER_S`
        whose last turn was not yet announced. culture-rules triggers on it and runs
        ``embodiment history export --id``; a continued conversation settles again.
        """
        thread = threading.Thread(target=self._settle_worker, name="embodiment-settle", daemon=True)
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001  # no watch: nothing is announced, said aloud
            self._record(APP_BOOTSTRAP_DEGRADED, f"settle watch: {_describe(exc)}")
            return
        self._settle_thread = thread

    def _settle_worker(self) -> None:
        ledger = SettledLedger(Path(self._state.dir) / SETTLED_NAME)
        announced = ledger.load()
        while not self._worker_stop.is_set():
            self._settle_tick(ledger, announced, time.time())
            self._settle_kick.wait(SETTLE_CHECK_S)
            self._settle_kick.clear()

    def _settle_tick(self, ledger: SettledLedger, announced: dict[str, float], now: float) -> int:
        """One look: publish what settled, remember it. Returns how many. Never raises."""
        try:
            with self._lock:
                ended = frozenset(self._ended_conversations)
            listed = self._history().conversations()["conversations"]
            due = settled(listed, announced, now, ended=ended)
        except Exception as exc:  # noqa: BLE001  # a log listing must not end the watch
            self._record(APP_TURN_FAILED, f"settle watch: {_describe(exc)}")
            return 0
        for summary in due:
            self._publish(
                "conversation",
                {
                    "id": summary["id"],
                    "status": "settled",
                    "last": summary["last"],
                    "turns": summary["turns"],
                },
            )
            announced[summary["id"]] = float(summary["last"])
        if due:
            with self._lock:
                # Ended skips the quiet period ONCE: a conversation continued later
                # settles by the normal rule (review of PR #101).
                for summary in due:
                    self._ended_conversations.pop(summary["id"], None)
            saved = ledger.save(announced)
            with self._lock:
                self._settle_announced += len(due)
                self._settle_save_failures += 0 if saved else 1
        self._index_conversations(announced)
        return len(due)

    def _index_conversations(self, announced: dict[str, float]) -> None:
        """Index what has settled into Gwen's own conversation index (d8). Never raises.

        The catalog is every announced conversation whose last turn is the one it
        was announced at (still settled); one continued since is out until it
        settles again. A live turn is never kept waiting: the tick skips.
        """
        lane = self._conversations
        if lane is None or self.live_turn_held():
            return
        try:
            listed = self._history().conversations()["conversations"]
            settled_ids = [c["id"] for c in listed if announced.get(c["id"]) == c["last"]]
            result = conversations_module.index_settled(lane.index, self._history(), settled_ids)
        except Exception as exc:  # noqa: BLE001  # IndexRefused, or a log fault
            with self._lock:
                self._conversations_index_failures += 1
            self._record(APP_CONVERSATIONS_INDEX_FAILED, _describe(exc), once=True)
            return
        with self._lock:
            self._conversations_indexed += result["indexed"]
            self._conversations_waiting = result["waiting"]

    def _stop_settle(self, deadline: float) -> bool:
        thread = self._settle_thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    def _stop_library(self, deadline: float) -> bool:
        """Stop the library worker inside *deadline*. A GET in flight is bounded by the
        client's own deadline, not this one, and is then reported unfinished."""
        lane = self._library
        if lane is None:
            return True
        lane.stop.set()
        thread = self._library_thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()
