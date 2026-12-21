"""The presence engine's output: history, stamping, emission and rendering.

A mixin of :class:`embodiment.presence_engine.PresenceEngine`; methods moved unchanged.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment.contract import SensesRecord
from embodiment.presence_engine.constants import _RELAY_PREFIX
from embodiment.presence_engine.shapes import PresenceTurn


class _PresenceOutput:
    """The output methods of :class:`~embodiment.presence_engine.PresenceEngine`."""

    def _history(self) -> Optional[list[dict[str, str]]]:
        """Read the optional history provider; a failure is recorded, then dropped."""
        provider = self._history_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception:  # recorded below; never fatal, never retried
            self._history_provider = None
            self._records.append(SensesRecord(point="history", degraded=True))
            return None

    def _stamp(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Add ``at`` only when a clock was injected — never a fabricated zero."""
        if self._clock is not None:
            entry["at"] = self._clock()
        return entry

    def _emit(self, turns: list[PresenceTurn]) -> None:
        """Record each turn into the ledger, then render it."""
        for turn in turns:
            if turn.chat_entry is not None:
                self._chat.append(turn.chat_entry)
            if turn.injection is not None:
                self._injections.append(turn.injection)
            self._render_turn(turn)

    def _render_turn(self, turn: PresenceTurn) -> None:
        """Display one turn's operator-facing text (side effects already applied)."""
        entry = turn.chat_entry
        if entry is not None:
            text = str(entry.get("text") or "").strip()
            if text:
                self._io.render(f"{self._speaker}: {text}")
                self._narrate(text)
        if turn.injection is not None:
            relay = str(turn.injection.get("text") or "").strip()
            if relay:
                # Relays are shown, not spoken: the voice says what the operator
                # is told, never what is whispered into the loop.
                self._io.render(f"{_RELAY_PREFIX}{relay}")
