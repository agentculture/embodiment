"""The event inlet's default conversation (moved from :mod:`embodiment.arrivals.inlet`)."""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.arrivals.default import SET_BY_MOVE, SET_BY_OPERATOR, valid_id
from embodiment.arrivals.inlet_common import (
    _D_CREATED,
    _D_MOVES,
    ARRIVALS_DEFAULT_AGENT_CODE,
    ARRIVALS_DEFAULT_MISSING_CODE,
    ARRIVALS_DEFAULT_OPEN_FAILED_CODE,
    ARRIVALS_DEFAULT_SAVE_FAILED_CODE,
    ARRIVALS_DEFAULT_UNREADABLE_CODE,
    _default_answer,
    _refusal,
    new_conversation_id,
)


class _InletDefault:
    """The default conversation: keep, view, move, start a new one."""

    def _keep_default(self, conversation: str, how: str) -> None:
        """Save the default an event set; when the save fails it is held in memory."""
        if not self._default.set(conversation, how):
            self._default.hold(conversation)
            self._host.record(
                ARRIVALS_DEFAULT_SAVE_FAILED_CODE,
                "the default conversation could not be saved; it is held until a restart",
            )

    def _current_default(self) -> Optional[str]:
        """The default's id; records an unreadable state file once."""
        current = self._default.get()
        if self._default.unreadable and not self._unreadable_recorded:
            self._unreadable_recorded = True
            self._host.record(
                ARRIVALS_DEFAULT_UNREADABLE_CODE,
                "the default conversation's file was set aside; there is no default yet",
            )
        return current

    # -- the operator's routes (GET and POST /api/arrivals/default) ---------------------
    def _live_id(self) -> Optional[str]:
        """The daemon's live conversation's id now, or None (none, or no way to ask)."""
        asker = self._host.live_conversation
        return asker() if asker is not None else None

    def _is_live(self, conversation: Optional[str]) -> bool:
        return conversation is not None and conversation == self._live_id()

    def default_view(self) -> dict[str, Any]:
        """``{"ok", "conversation_id" (or None), "exists", "live"}``; *live* is true when the
        default is the daemon's live conversation now."""
        with self._lock:
            current = self._current_default()
            exists = current is not None and self._host.conversation_exists(current)
            live = self._is_live(current)
        return _default_answer(current, exists, live)

    def move_default(self, conversation_id: Any) -> dict[str, Any]:
        """Make a conversation Gwen has the default. One she lacks is refused (404), one
        another agent holds over the mesh too (409); nothing changes then. Arrivals already
        stored stay where they are."""
        asker = self._host.agent_conversation  # asked outside this lock: it reads the daemon's
        agent = asker is not None and valid_id(conversation_id) and asker(conversation_id)
        with self._lock:
            if not (valid_id(conversation_id) and self._host.conversation_exists(conversation_id)):
                return _refusal(ARRIVALS_DEFAULT_MISSING_CODE, 404)
            if agent:
                return _refusal(ARRIVALS_DEFAULT_AGENT_CODE, 409)
            if not self._default.set(conversation_id, SET_BY_MOVE):
                return _refusal(ARRIVALS_DEFAULT_SAVE_FAILED_CODE, 503)
            self._default_counts[_D_MOVES] += 1
            live = self._is_live(conversation_id)
        return _default_answer(conversation_id, True, live)

    def move_default_live(self) -> dict[str, Any]:
        """Make the daemon's live conversation the default, whatever its id is, read now. It
        may have no turn yet (so no log: only the daemon knows it). With none, refused (404)
        and nothing changes. It writes no first row: the live conversation is not new."""
        with self._lock:
            live = self._live_id()
            if live is None or not valid_id(live):
                return _refusal(ARRIVALS_DEFAULT_MISSING_CODE, 404)
            if not self._default.set(live, SET_BY_MOVE):
                return _refusal(ARRIVALS_DEFAULT_SAVE_FAILED_CODE, 503)
            self._default_counts[_D_MOVES] += 1
        return _default_answer(live, True, True)

    def new_default(self) -> dict[str, Any]:
        """Open a new conversation for events (its first row the operator's kind) and make
        it the default. A row or a save that fails is refused (503) and the default stays."""
        opener = self._host.open_for_events
        with self._lock:
            conversation = new_conversation_id()
            if opener is None or not opener(conversation):
                return _refusal(ARRIVALS_DEFAULT_OPEN_FAILED_CODE, 503)
            if not self._default.set(conversation, SET_BY_OPERATOR):
                return _refusal(ARRIVALS_DEFAULT_SAVE_FAILED_CODE, 503)
            self._default_counts[_D_CREATED] += 1
        return _default_answer(conversation, True, False)

    def default_controls(self) -> dict[str, Callable[..., dict[str, Any]]]:
        """The four controls the server binds to ``/api/arrivals/default``."""
        return {
            "arrivals_default_get": self.default_view,
            "arrivals_default_move": self.move_default,
            "arrivals_default_new": self.new_default,
            "arrivals_default_live": self.move_default_live,
        }
