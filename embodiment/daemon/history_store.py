"""embodiment.daemon.history_store — the conversation history and the settled ledger.

Moved out of ``embodiment.daemon.history`` unchanged; ``history`` re-exports every name.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

from embodiment.daemon.history_constants import SETTLE_AFTER_S
from embodiment.daemon.history_funcs import _summary, _turns, _valid_id


def _facade() -> Any:
    """The ``history`` module, looked up at call time so a patch of its names lands."""
    from embodiment.daemon import history

    return history


class ConversationHistory:
    """Lists and reads the session logs under *sessions_dir*. Never raises."""

    def __init__(self, sessions_dir: Any, current: Optional[Any] = None) -> None:
        self._dir = Path(sessions_dir)
        #: A callable returning the live session's log path, or None.
        self._current = current

    def _current_id(self) -> Optional[str]:
        # The daemon's callable reads attributes only; were it ever to raise, the
        # route's own text-pool call records and answers it (no silent default here).
        path = self._current() if callable(self._current) else None
        return Path(path).stem if path else None

    def _logs(self) -> list[Path]:
        try:
            files = [p for p in self._dir.glob("*.jsonl") if p.is_file()]
        except OSError:
            return []
        try:
            files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return []
        return files[: _facade().MAX_CONVERSATIONS]

    def conversations(self) -> dict[str, Any]:
        """``{"conversations": [...]}``, newest first, empty ones left out."""
        current = self._current_id()
        out = []
        for path in self._logs():
            turns = _turns(path)
            if any(t["role"] == "user" for t in turns):
                out.append(_summary(path.stem, turns, path.stem == current))
        out.sort(key=lambda c: c["last"] or 0.0, reverse=True)
        return {"conversations": out}

    def conversation(self, conversation_id: Any) -> Optional[dict[str, Any]]:
        """One conversation's summary and turns, or None if there is no such log."""
        if not _valid_id(conversation_id):
            return None
        path = self._dir / f"{conversation_id}.jsonl"
        if not path.is_file():
            return None
        turns = _turns(path)
        return {
            "conversation": _summary(conversation_id, turns, conversation_id == self._current_id()),
            "turns": turns[-_facade().MAX_TURNS :],
        }


def settled(
    summaries: Iterable[dict[str, Any]],
    announced: dict[str, float],
    now: float,
    quiet_s: float = SETTLE_AFTER_S,
    *,
    ended: frozenset = frozenset(),
) -> list[dict[str, Any]]:
    """The conversations quiet for *quiet_s* whose last turn was not yet announced.

    *announced* maps an id to the ``last`` it was announced at; a continued
    conversation has a newer ``last``, so it settles — and is announced — again.
    The live conversation is no different: once quiet, it is settled too. One in
    *ended* (the operator started a new conversation) is settled at once.
    """
    out = []
    for summary in summaries:
        last = summary.get("last")
        if not isinstance(last, (int, float)):
            continue
        if summary["id"] not in ended and now - last < quiet_s:
            continue
        if announced.get(summary["id"], -1.0) >= last:
            continue
        out.append(summary)
    return out


class SettledLedger:
    """Which settled states were announced, kept across restarts. Never raises.

    A lost or unreadable file means every settled conversation is announced once
    more — harmless, because the export is keyed by the conversation id and the
    library item is updated, not duplicated.
    """

    def __init__(self, path: Any) -> None:
        self._path = Path(path)

    def load(self) -> dict[str, float]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            k: float(v)
            for k, v in data.items()
            if _valid_id(k) and isinstance(v, (int, float)) and not isinstance(v, bool)
        }

    def save(self, announced: dict[str, float]) -> bool:
        """Write atomically, 0600; keep only the newest :data:`MAX_CONVERSATIONS` x 4."""
        keep = dict(
            sorted(announced.items(), key=lambda kv: kv[1])[-_facade().MAX_CONVERSATIONS * 4 :]
        )
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".settled-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(keep, fh)
                os.chmod(tmp, 0o600)
                os.replace(tmp, self._path)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            return False
        return True
