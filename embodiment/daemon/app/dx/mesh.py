"""embodiment.daemon.app.dx.mesh — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The mesh residency. Split out of :mod:`embodiment.daemon.app` to keep each file under 400
lines: the methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import queue
import threading
from typing import Any, Mapping, Optional

from embodiment import mesh_judge
from embodiment.daemon.app.codes import _describe
from embodiment.daemon.app.lanes import (
    APP_MESH_DOWN,
    APP_MESH_FAILED,
    APP_MESH_INBOX_FULL,
    APP_MESH_JUDGE_FAILED,
    MESH_CONVERSATIONS_KEPT,
    MESH_PENDING_ANSWERS,
    MeshLane,
)
from embodiment.daemon.app.turn_helpers import _mesh_addressed
from embodiment.mesh_asks import EXPIRED
from embodiment.mesh_asks import MAX_TEXT_CHARS as MESH_MAX_TEXT_CHARS
from embodiment.mesh_client import MeshMessage


class _MeshMixin:
    """DaemonApp: the mesh residency."""

    # ── the mesh residency (t15) ──────────────────────────────────────────

    def _start_mesh(self) -> None:
        """Build and start the mesh client (switch on), and its worker. Never raises.

        Off — ``EMBODIMENT_MESH=off`` or no factory — builds no client and starts no
        worker: nothing is ever sent, and ``ask_culture`` is a recorded refusal.
        """
        lane = self._mesh
        if lane is None:
            return
        try:
            seen = {a["ask_id"] for a in lane.book.all() if a.get("status") == EXPIRED}
        except Exception as exc:  # noqa: BLE001  # the book never raises; a fault is recorded
            self._record(APP_MESH_FAILED, f"asks: {_describe(exc)}", source="mesh")
            seen = set()
        with self._lock:
            # Asks that expired before this start were announced by the run they
            # expired in (or, while it was down, are shown by the book): not again.
            self._mesh_expired |= seen
        if not lane.config.enabled or lane.client_factory is None:
            self._publish("state", {"component": "mesh", "status": "off"})
            return
        self._mesh_connect()
        thread = threading.Thread(target=self._mesh_worker, name="embodiment-mesh", daemon=True)
        self._mesh_thread = thread
        thread.start()

    def _mesh_connect(self) -> None:
        lane = self._mesh
        if lane is None or lane.client_factory is None:
            return
        try:
            client = lane.client_factory(lane.config, self._on_mesh_message)
            if lane.presence is not None:
                lane.presence.attach(client)  # before start: the first 001 carries it
            client.start()
        except Exception as exc:  # noqa: BLE001  # degrade, never raise: no mesh this run
            self._record(APP_MESH_DOWN, f"client: {_describe(exc)}", source="mesh")
            return
        self._mesh_client = client

    def _stop_mesh(self, deadline: float) -> bool:
        """Stop the worker and close the client within *deadline*. True when both did."""
        lane = self._mesh
        if lane is None:
            return True
        self._mesh_stop.set()
        if lane.presence is not None:
            lane.presence.attach(None)
        share = max(0.05, float(deadline) / 2)
        client = self._mesh_client
        graceful = True
        if client is not None:
            report = client.close(deadline=share)
            graceful = bool(getattr(report, "graceful", True)) if report is not None else True
        thread = self._mesh_thread
        if thread is not None:
            thread.join(timeout=share)
            graceful = graceful and not thread.is_alive()
        return graceful

    def _on_mesh_message(self, message: MeshMessage) -> None:
        """The client's callback, on ITS loop thread: count, queue, return at once."""
        with self._lock:
            self._mesh_counts["inbound"] += 1
        if self._stopping or self._mesh_stop.is_set():
            return
        try:
            self._mesh_inbox.put_nowait(message)
        except queue.Full:
            with self._lock:
                self._mesh_counts["inbox_dropped"] += 1
            self._record(
                APP_MESH_INBOX_FULL,
                "a mesh message was dropped: the inbox is full",
                source="mesh",
                once=True,
            )

    def _mesh_worker(self) -> None:
        lane = self._mesh
        assert lane is not None  # nosec B101 - started only with a lane
        wait = max(0.01, float(lane.tick_s))
        while not self._mesh_stop.is_set():
            try:
                message: Optional[MeshMessage] = self._mesh_inbox.get(timeout=wait)
            except queue.Empty:
                message = None
            if message is not None and not self._mesh_stop.is_set():
                self._safely(
                    lambda inbound=message: self._mesh_handle(inbound), APP_MESH_FAILED, "mesh"
                )
            self._safely(self._mesh_tick, APP_MESH_FAILED, "mesh-tick")

    def _mesh_handle(self, message: MeshMessage) -> None:
        """One inbound message: an answer to one of Gwen's asks, a mention, or chatter."""
        lane = self._mesh
        if lane is None or self._stopping:
            return
        where = message.channel or message.sender
        try:
            self._mesh_dispatch(lane, message, where)
        finally:
            # Context for the next judgement: every line, after it was judged itself, except
            # a pure self-report, which carries nothing and could read as "settled".
            if not mesh_judge.is_status_line(message.text):
                self._mesh_recent.add(where, message.sender, message.text, message.thread or None)

    def _mesh_dispatch(self, lane: MeshLane, message: MeshMessage, where: str) -> None:
        if mesh_judge.is_status_line(message.text):
            # Every sentence is a self-report ("I've responded to ...", "I will continue to
            # monitor ..."): no answer in it, so neither the judge nor the rules see it, and
            # it is not joined to an answer as a continuation (live run, 2026-11-01)
            with self._lock:
                self._mesh_counts["status_lines_skipped"] += 1
            if _mesh_addressed(message):
                self._mesh_agent_turn(message)
            return
        if not (message.thread or message.mention) and message.text:
            # A plain line right after an answer from the same sender is its next line
            # (IRC sends each line on its own; review of #117).
            more = lane.book.continuation(message.sender, where, message.text)
            if more is not None:
                self._mesh_answer_continued(message, more)
                return
        matched = self._mesh_match(lane, message, where)
        if matched is not None:
            self._mesh_answer_arrived(message, matched)
        elif _mesh_addressed(message):
            self._mesh_agent_turn(message)

    def _mesh_match(
        self, lane: MeshLane, message: MeshMessage, where: str
    ) -> Optional[dict[str, Any]]:
        """The ask *message* answers: the judge's call when it can make one, else the rules.

        The judge (operator, 2026-10-31: "Was it for me?") runs only while an ask is
        listening in that channel or thread, so ordinary chatter costs no model call.
        """
        thread = message.thread or None
        if lane.judge is not None and message.text:
            candidates = lane.book.candidates(message.sender, where, thread)
            if candidates:
                verdict = self._mesh_judge(lane, message, candidates)
                if verdict is not None and verdict.ok:
                    if verdict.ask_id is None:
                        return None
                    return lane.book.attach(verdict.ask_id, message.sender, where, message.text)
        if message.thread or message.mention:
            return lane.book.answer(
                lane.config.nick, message.sender, where, message.text, thread=thread
            )
        return None

    def _mesh_judge(
        self, lane: MeshLane, message: MeshMessage, candidates: list[dict[str, Any]]
    ) -> Optional[mesh_judge.Verdict]:
        """One judge call, counted; ``None`` past the budget. A failure is recorded."""
        if not self._mesh_judge_budget.take():
            with self._lock:
                self._mesh_counts["judge_over_budget"] += 1
            self._record(
                APP_MESH_JUDGE_FAILED,
                "over the judge budget: the rules decided",
                source="mesh",
                once=True,
            )
            return None
        complete = lane.judge
        if isinstance(complete, str):
            role = complete

            def complete(messages: list[dict[str, Any]]) -> Any:
                return self._judge_complete(role, messages)

        with self._lock:
            self._mesh_counts["judge_calls"] += 1
        where = message.channel or message.sender
        verdict = mesh_judge.judge(
            complete,
            own_nick=lane.config.nick,
            asks=candidates,
            recent=self._mesh_recent.lines(where),
            sender=message.sender,
            text=message.text,
            thread=message.thread or None,
        )
        with self._lock:
            if not verdict.ok:
                self._mesh_counts["judge_failed"] += 1
            elif verdict.ask_id is None:
                self._mesh_counts["judge_not_answers"] += 1
            else:
                self._mesh_counts["judge_answers"] += 1
        if not verdict.ok:
            detail = f"{verdict.reason}: the rules decided"
            if verdict.note:
                # The note is a safe_reason description: class names and facts
                # only, never the exception's message (safe_reason.py docstring).
                detail = f"{verdict.reason}: the rules decided [{verdict.note}]"
            self._record(APP_MESH_JUDGE_FAILED, detail, source="mesh")
        return verdict

    def _judge_complete(self, role: str, messages: list[dict[str, Any]]) -> Any:
        """The judge's completion on the daemon's own seam, as *role*, no tools."""
        seam = self._seam
        if seam is None:
            raise RuntimeError("no seam for the judge")
        with (
            self._role_holder.using(role, mesh_judge.JUDGE_DEADLINE_S),
            self._role_holder.streaming(None),
        ):
            return seam(messages)

    def _mesh_answer_continued(self, message: MeshMessage, more: Mapping[str, Any]) -> None:
        """Join a continued line to its answer while it waits; queue it if one was read."""
        conversation = str(more.get("conversation_id") or "")
        ask_id = str(more.get("ask_id") or "")
        with self._lock:
            self._mesh_counts["answer_lines_continued"] += 1
            pending = self._mesh_answers.setdefault(conversation, [])
            waiting = next(
                (
                    a
                    for a in reversed(pending)
                    if a["ask_id"] == ask_id and a["nick"] == message.sender
                ),
                None,
            )
            if waiting is not None:
                waiting["text"] = f"{waiting['text']}\n{message.text}"[:MESH_MAX_TEXT_CHARS]
            elif len(pending) < MESH_PENDING_ANSWERS:
                pending.append({"nick": message.sender, "text": message.text, "ask_id": ask_id})
            self._mesh_answers.move_to_end(conversation)

    def _mesh_answer_arrived(self, message: MeshMessage, matched: Mapping[str, Any]) -> None:
        """An answer to an ask: its conversation's next turn reads it, fenced (c14)."""
        conversation = str(matched.get("conversation_id") or "")
        ask_id = str(matched.get("ask_id") or "")
        with self._lock:
            self._mesh_counts["asks_answered"] += 1
            pending = self._mesh_answers.setdefault(conversation, [])
            if len(pending) < MESH_PENDING_ANSWERS:
                pending.append({"nick": message.sender, "text": message.text, "ask_id": ask_id})
            self._mesh_answers.move_to_end(conversation)
            while len(self._mesh_answers) > MESH_CONVERSATIONS_KEPT:
                self._mesh_answers.popitem(last=False)
        self._publish_mesh(
            "answer_arrived",
            conversation,
            ask_id=ask_id,
            nick=message.sender,
            channel=message.channel,
            thread=message.thread or None,
            text=message.text,
            late=bool(matched.get("late")),
            after_expiry=bool(matched.get("after_expiry")),
            ambiguous=bool(matched.get("ambiguous")),
            rule=matched.get("rule"),
        )
        self._mesh_notice(
            f"mesh-answer-{ask_id}",
            self._mesh_notice_text("answered", message.sender, conversation),
        )
