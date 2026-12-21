"""The persisted :class:`AskBook` of :mod:`embodiment.mesh_asks`.

Split out of it; ``mesh_asks`` re-exports it.

Pure state plus one 0600 JSON file (the store pattern of :mod:`embodiment.daemon.reading`):
no IRC client is imported, inputs are plain values (nick, channel, text, time).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.mesh_asks_match import (
    ANSWERED,
    CONTINUATION_S,
    DEFAULT_EXPIRY_S,
    EXPIRED,
    FAILED,
    MAX_ANSWERS_PER_ASK,
    MAX_ASKS_PER_TURN,
    MAX_KEPT_ASKS,
    MAX_MESH_TURNS,
    MAX_OPEN_ASKS,
    MAX_TEXT_CHARS,
    MESH_TURN_WINDOW_S,
    OPEN,
    REFUSE_MESH_TURN,
    REFUSE_OPEN_CAP,
    REFUSE_RATE,
    REFUSE_SAVE,
    REFUSE_TURN_LIMIT,
    RULE_JUDGED,
    SYSTEM_SENDER_PREFIX,
    Match,
    match_answer,
    thread_name,
)


@dataclass(frozen=True)
class Result:
    ok: bool
    ask: Optional[dict[str, Any]] = None
    refusal: Optional[str] = None


class AskBook:
    """Open asks, kept across restarts. Never raises."""

    def __init__(
        self,
        path: Any,
        clock: Callable[[], float] = time.time,
        expiry_s: float = DEFAULT_EXPIRY_S,
    ) -> None:
        self._path = Path(path)
        self._clock = clock
        self._expiry_s = expiry_s
        self._lock = threading.Lock()
        self._asks: Optional[dict[str, dict[str, Any]]] = None
        #: (sender, channel) -> (ask_id, at) of the last answer line, for continuation.
        self._last_answer: dict[tuple[str, str], tuple[str, float]] = {}
        self._turns_asked: dict[str, int] = {}
        self._mesh_turns: set[str] = set()
        self._mesh_starts: list[float] = []
        self.refusals: list[dict[str, Any]] = []
        self.save_failures = 0
        self.unreadable = 0

    # -- persistence -------------------------------------------------------------------
    @staticmethod
    def _valid(ask_id: Any, ask: Any) -> bool:
        return (
            isinstance(ask_id, str)
            and isinstance(ask, dict)
            and all(isinstance(ask.get(k), str) for k in ("conversation_id", "channel"))
            and all(isinstance(ask.get(k), (int, float)) for k in ("posted_at", "expires_at"))
            and ask.get("status") in (OPEN, ANSWERED, EXPIRED, FAILED)
        )

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._asks is None:
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except (FileNotFoundError, NotADirectoryError):
                data = {}
            except (OSError, ValueError):
                self.unreadable += 1
                try:
                    os.replace(self._path, self._path.with_name(f"{self._path.name}.unreadable"))
                except OSError:
                    self.save_failures += 1
                data = {}
            self._asks = {
                k: {**v, "ask_id": k}
                for k, v in (data.items() if isinstance(data, dict) else ())
                if self._valid(k, v)
            }
        return self._asks

    def _save(self, asks: dict[str, dict[str, Any]]) -> bool:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".mesh-asks-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(asks, fh)
                os.chmod(tmp, 0o600)
                os.replace(tmp, self._path)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            self.save_failures += 1
            return False
        return True

    def _expire(self, asks: dict[str, dict[str, Any]], now: float) -> bool:
        """Mark the asks whose time ran out; whether any changed."""
        changed = False
        for ask in asks.values():
            if ask["status"] == OPEN and now >= ask["expires_at"]:
                ask["status"] = EXPIRED  # shown, never dropped
                changed = True
        return changed

    def _refuse(self, code: str, **fields: Any) -> Result:
        self.refusals.append({"code": code, "at": self._clock(), **fields})
        del self.refusals[:-100]
        return Result(False, refusal=code)

    # -- turns and bounds --------------------------------------------------------------
    def begin_turn(self, turn_id: str, mesh_started: bool = False) -> Result:
        """Register a turn. A mesh-started turn is rate-capped and may reply, never ask."""
        with self._lock:
            now = self._clock()
            if mesh_started:
                self._mesh_starts = [t for t in self._mesh_starts if now - t < MESH_TURN_WINDOW_S]
                if len(self._mesh_starts) >= MAX_MESH_TURNS:
                    return self._refuse(REFUSE_RATE, turn_id=turn_id)
                self._mesh_starts.append(now)
                self._mesh_turns.add(turn_id)
            self._turns_asked.setdefault(turn_id, 0)
            return Result(True)

    def end_turn(self, turn_id: str) -> None:
        """Stamp the turn's asks as ended: an answer after this is late."""
        with self._lock:
            asks = self._load()
            now = self._clock()
            changed = False
            for ask in asks.values():
                if ask.get("turn_id") == turn_id and ask.get("turn_ended_at") is None:
                    ask["turn_ended_at"] = now
                    changed = True
            if changed:
                self._save(asks)
            self._turns_asked.pop(turn_id, None)
            self._mesh_turns.discard(turn_id)

    # -- asks --------------------------------------------------------------------------
    def open_ask(
        self,
        turn_id: str,
        conversation_id: str,
        channel: str,
        text: str = "",
        msgid: Optional[str] = None,
    ) -> Result:
        with self._lock:
            now = self._clock()
            if turn_id in self._mesh_turns:
                return self._refuse(REFUSE_MESH_TURN, turn_id=turn_id)
            if self._turns_asked.get(turn_id, 0) >= MAX_ASKS_PER_TURN:
                return self._refuse(REFUSE_TURN_LIMIT, turn_id=turn_id)
            asks = self._load()
            self._expire(asks, now)
            if sum(1 for a in asks.values() if a["status"] == OPEN) >= MAX_OPEN_ASKS:
                return self._refuse(REFUSE_OPEN_CAP, turn_id=turn_id)
            ask_id = uuid.uuid4().hex[:16]
            ask = {
                "ask_id": ask_id,
                "turn_id": turn_id,
                "conversation_id": conversation_id,
                "channel": channel,
                "text": (text or "")[:MAX_TEXT_CHARS],
                "thread": thread_name(ask_id),
                "msgid": msgid,
                "posted_at": now,
                "expires_at": now + self._expiry_s,
                "turn_ended_at": None,
                "status": OPEN,
                "answers": [],
            }
            asks[ask_id] = ask
            for old in sorted(asks.values(), key=lambda a: a["posted_at"])[:-MAX_KEPT_ASKS]:
                if old["status"] != OPEN:
                    asks.pop(old["ask_id"], None)
            if not self._save(asks):
                asks.pop(ask_id, None)
                return self._refuse(REFUSE_SAVE, turn_id=turn_id)
            self._turns_asked[turn_id] = self._turns_asked.get(turn_id, 0) + 1
            return Result(True, ask=dict(ask))

    def fail(self, ask_id: str) -> bool:
        """Close an OPEN ask whose post failed (r8), so it holds no open-ask slot.

        ``True`` when an open ask was closed (and saved); ``False`` for an unknown or
        already-closed id. The ask is kept, marked :data:`FAILED`, and never matched.
        """
        with self._lock:
            asks = self._load()
            ask = asks.get(ask_id)
            if ask is None or ask["status"] != OPEN:
                return False
            ask["status"] = FAILED
            self._save(asks)
            return True

    def continuation(self, sender: str, channel: str, text: str) -> Optional[dict[str, Any]]:
        """A plain line that continues *sender*'s answer in *channel* (within
        :data:`CONTINUATION_S` of its last line): appended to that answer. None otherwise."""
        if sender.lower().startswith(SYSTEM_SENDER_PREFIX) or not (text or "").strip():
            return None
        key = (sender.lower(), channel.lower())
        with self._lock:
            now = self._clock()
            last = self._last_answer.get(key)
            if last is None or now - last[1] > CONTINUATION_S:
                return None
            asks = self._load()
            ask = asks.get(last[0])
            if ask is None or not ask["answers"]:
                return None
            entry = ask["answers"][-1]
            entry["text"] = f"{entry['text']}\n{text}"[:MAX_TEXT_CHARS]
            self._save(asks)
            self._last_answer[key] = (last[0], now)
            return {
                "ask_id": last[0],
                "conversation_id": ask["conversation_id"],
                "late": bool(entry.get("late")),
                "ambiguous": bool(entry.get("ambiguous")),
                "rule": entry.get("rule"),
                "after_expiry": bool(entry.get("after_expiry")),
                "continued": True,
            }

    def candidates(
        self, sender: str, channel: str, thread: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """The asks a message from *sender* in *channel* (or *thread*) could answer,
        oldest first: the channel's asks still listening (open or answered, not expired)
        and the thread's own ask whatever its state (d2). For the judge; never raises."""
        if sender.lower().startswith(SYSTEM_SENDER_PREFIX):
            return []
        with self._lock:
            now = self._clock()
            asks = self._load()
            if self._expire(asks, now):
                self._save(asks)
            found = [
                a
                for a in asks.values()
                if (thread and a.get("thread") == thread and a["status"] != FAILED)
                or (
                    a["status"] in (OPEN, ANSWERED)
                    and now < a["expires_at"]
                    and a["channel"].lower() == channel.lower()
                )
            ]
            return [dict(a) for a in sorted(found, key=lambda a: a["posted_at"])]

    def attach(
        self, ask_id: str, sender: str, channel: str, text: str, rule: str = RULE_JUDGED
    ) -> Optional[dict[str, Any]]:
        """Record *text* as an answer to *ask_id* (the judge's choice). None if unknown."""
        with self._lock:
            now = self._clock()
            asks = self._load()
            self._expire(asks, now)
            ask = asks.get(ask_id)
            if ask is None or ask["status"] == FAILED:
                return None
            ended = ask.get("turn_ended_at")
            after_expiry = ask["status"] == EXPIRED or now >= ask["expires_at"]
            late = (ended is not None and now > ended) or after_expiry
            matched = Match(ask_id, ask["conversation_id"], False, late, rule, after_expiry)
            return self._record_answer(asks, matched, sender, channel, text, now)

    def _record_answer(
        self,
        asks: dict[str, dict[str, Any]],
        m: Match,
        sender: str,
        channel: str,
        text: str,
        now: float,
    ) -> dict[str, Any]:
        """Append the answer to its ask, save, and remember it for continuation lines."""
        ask = asks[m.ask_id]
        if len(ask["answers"]) < MAX_ANSWERS_PER_ASK:
            ask["answers"].append(
                {
                    "sender": sender,
                    "text": (text or "")[:MAX_TEXT_CHARS],
                    "at": now,
                    "late": m.late,
                    "ambiguous": m.ambiguous,
                    "rule": m.rule,
                    "after_expiry": m.after_expiry,
                }
            )
        ask["status"] = ANSWERED
        self._save(asks)
        self._last_answer[(sender.lower(), channel.lower())] = (m.ask_id, now)
        return {
            "ask_id": m.ask_id,
            "conversation_id": m.conversation_id,
            "late": m.late,
            "ambiguous": m.ambiguous,
            "rule": m.rule,
            "after_expiry": m.after_expiry,
        }

    def answer(
        self,
        own_nick: str,
        sender: str,
        channel: str,
        text: str,
        reply_to: Optional[str] = None,
        thread: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Attach a message to its ask. Returns the match with the ask's ids, or None."""
        with self._lock:
            now = self._clock()
            asks = self._load()
            expired = self._expire(asks, now)
            m = match_answer(
                list(asks.values()), own_nick, sender, channel, text, now, reply_to, thread
            )
            if m is None:
                if expired:  # only a real change is written (review of #117)
                    self._save(asks)
                return None
            return self._record_answer(asks, m, sender, channel, text, now)

    def all(self) -> list[dict[str, Any]]:
        """Every kept ask, oldest first; expired ones are shown, never dropped."""
        with self._lock:
            asks = self._load()
            self._expire(asks, self._clock())
            return [dict(a) for a in sorted(asks.values(), key=lambda a: a["posted_at"])]
