"""embodiment.daemon.app_dx_record — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The mesh and library setup and the ONE recording path. Split out of
:mod:`embodiment.daemon.app` to keep each file under 400 lines: the methods moved here
unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment import mesh_judge
from embodiment.bus import fold_degradation
from embodiment.daemon import reading as daemon_reading
from embodiment.daemon.app_codes import (
    APP_PUBLISH_FAILED,
    APP_REPLY_SECRET_SCRUBBED,
    REPLY_REDACTED,
    _as_text,
    _describe,
    _safe_name,
    _safe_reason_text,
)
from embodiment.daemon.app_lanes import MESH_INBOX_SIZE, MeshLane
from embodiment.daemon.app_library import APP_LIBRARY_UNAVAILABLE, LibraryLane
from embodiment.daemon.app_names import APP_SOURCE, MAX_DEGRADATION_CODES
from embodiment.daemon.app_sources import _parse_todo_item
from embodiment.daemon.recall_events import Unprompted
from embodiment.library.todo_source import TodoSource
from embodiment.mesh_client import MeshMessage


class _RecordMixin:
    """DaemonApp: the mesh and library setup and the ONE recording path."""

    def _init_mesh(self, lane: Optional[MeshLane]) -> None:
        """The mesh lane's state (t15). With no lane, ``status()["mesh"]`` is ``None``."""
        self._mesh = lane
        self._mesh_client: Any = None
        self._mesh_inbox: "queue.Queue[MeshMessage]" = queue.Queue(maxsize=MESH_INBOX_SIZE)
        self._mesh_stop = threading.Event()
        self._mesh_thread: Optional[threading.Thread] = None
        #: Counters that move (lesson 3): a healthy-looking state is not a heard message.
        self._mesh_counts = {
            "asks_posted": 0,
            "asks_answered": 0,
            "answer_lines_continued": 0,
            "judge_calls": 0,
            "judge_answers": 0,
            "judge_not_answers": 0,
            "judge_failed": 0,
            "judge_over_budget": 0,
            "asks_expired": 0,
            "agent_turns": 0,
            "inbound": 0,
            "inbox_dropped": 0,
            "replies_sent": 0,
            "reply_failures": 0,
            "nick_retries": 0,
            "guarded_writes": 0,
            "notices_skipped_voice_off": 0,
            "claims_unbacked": 0,
            "status_lines_skipped": 0,
            "routed_turns": 0,
        }
        self._mesh_refusals: dict[str, int] = {}
        #: The channels' recent lines and the judge's call budget (review of #117, 3).
        self._mesh_recent = mesh_judge.RecentLines()
        self._mesh_judge_budget = mesh_judge.JudgeBudget()
        self._mesh_turn_seq = 0
        #: Each agent's open conversation, by casefolded nick; and every agent
        #: conversation's nick, by session id (the label the page shows).
        self._mesh_agents: "OrderedDict[str, Any]" = OrderedDict()
        self._mesh_nicks: "OrderedDict[str, str]" = OrderedDict()
        #: Arrived answers waiting for their conversation's next turn.
        self._mesh_answers: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
        self._mesh_expired: set[str] = set()
        self._mesh_health: Optional[str] = None
        self._mesh_retry_at: Optional[float] = None
        self._mesh_retried = False
        #: Spoken notices go through the ONE unprompted entry, with its own dedup keys.
        self._mesh_notices = Unprompted(
            speak=self._voice_speak,
            floor_held=self._floor_held,
            clock=self._clock,
            busy=self._voice_reply_in_flight,
            record=lambda code, reason: self._record(code, reason, source="mesh"),
        )

    def _init_library(self, lane: Optional[LibraryLane]) -> None:
        """The library lane's state (t13). With no lane every counter stays zero."""
        self._library = lane
        #: Reading aloud (embodiment#107): saved positions and the next/heard machine
        #: over the lane's ONE document provider. No lane, no reader.
        self._reading_positions: Optional[daemon_reading.ReadingPositions] = None
        self._reader: Optional[daemon_reading.Reader] = None
        if lane is not None:
            self._reading_positions = daemon_reading.ReadingPositions(
                Path(self._state.dir) / daemon_reading.POSITIONS_NAME
            )
            self._reader = daemon_reading.Reader(
                self._reading_positions, self._reading_document, self._reading_listed
            )
        self._library_thread: Optional[threading.Thread] = None
        self._library_tool_calls: dict[str, int] = {}
        #: The fixed code each library part ("catalog", "retrieve", "documents") is
        #: failing with, so a fault is recorded once per transition and the recovery
        #: publishes ``state`` ``library`` ``online``.
        self._library_faults: dict[str, str] = {}
        self._library_guarded_writes = 0
        self._typed_in_flight = 0
        #: The To-dos: the library's ``kind=todo`` items (embodiment#105), read on the
        #: library worker every ``todo_interval_s``; None without a library.
        self._todo_source: Optional[TodoSource] = (
            TodoSource(lane.client, parse=_parse_todo_item, clock=time.time)
            if lane is not None
            else None
        )
        #: True once a check read every to-do item: before that, an empty source is
        #: "not read yet", never "no to-dos", and marks are never reconciled against it.
        self._todos_loaded = False
        #: The source's code while it is degraded (one record per transition).
        self._todos_down: Optional[str] = None
        #: The code an unreadable to-do item gave at the last check (the source stays up).
        self._todos_item_code: Optional[str] = None
        self._todo_checks_deferred = 0
        self._todo_resends_published = 0
        if lane is not None and self._seam is None:
            self._record(
                APP_LIBRARY_UNAVAILABLE,
                "the model seam was bound before the daemon saw it; no library tool can be bound",
            )

    # ── the ONE recording path ───────────────────────────────────────────

    def _record(
        self, code: str, reason: object, *, source: str = APP_SOURCE, once: bool = False
    ) -> None:
        """Count it, append it to the crash ledger, publish it. Never raises.

        The ledger is appended BEFORE the event is published, and that order
        is deliberate: the ledger is the crash record (t4 ``fsync``-s every
        append), so a process killed between the two keeps the durable fact
        and loses only the notification. A reader that has seen the ledger
        record has therefore not necessarily seen the event yet — they are
        eventually both, never atomically.

        *once* is for the per-frame paths: a capture that fails once fails
        30 times a second, and a ledger that is deliberately unbounded (t4)
        must not be the thing that fills the disk. The FIRST occurrence of
        that code is recorded in full and every repeat only bumps the count
        in :meth:`status` — the same "degrade once, count after" discipline
        :mod:`embodiment.realtime.client` and :mod:`embodiment.events` use.
        """
        safe_code = _safe_name(code)
        safe_text = _safe_reason_text(reason)
        with self._lock:
            seen = self._degradation_counts.get(safe_code)
            if seen is None and len(self._degradation_counts) >= MAX_DEGRADATION_CODES:
                safe_code = "app-degradation-codes-capped"
                seen = self._degradation_counts.get(safe_code)
            self._degradation_counts[safe_code] = (seen or 0) + 1
            if once and seen:
                return
        try:
            self._state.ledger.append(safe_code, safe_text)
        except Exception:  # noqa: BLE001  # the ledger promises never to raise; count anyway
            with self._lock:
                self._ledger_errors += 1
        self._publish_degradation(_safe_name(source), safe_code, safe_text)

    def _publish_degradation(self, source: str, code: str, reason: str) -> None:
        """The one publish that must never re-enter :meth:`_record`."""
        try:
            self._bus.publish("degradation", {"source": source, "code": code, "reason": reason})
        except Exception:  # noqa: BLE001  # an injected bus is not trusted; count, never recurse
            with self._lock:
                self._publish_errors += 1

    def _scrub_reply(self, text: object) -> str:
        """Take the secrets out of a model reply before anything keeps it.

        The gateway is not trusted with its own key. A reply is *persisted*
        (the 0600 transcript, the session record in the private store),
        *published* (the ``reply`` event, which every dashboard viewer
        receives) and *spoken* — so a gateway that echoes the bearer token
        back inside ``message.content``, or an error page that quotes it,
        would put it in all three. The realtime client already guards this
        class on its own wire
        (:func:`embodiment.realtime.client._safe`); the HTTP seam did not,
        which is the wave review's one finding.

        Both spellings are checked, through the same helper the dashboard
        server uses (:func:`embodiment.http.server.redaction_forms`): the raw
        secret, and the secret as JSON would write it, because a key
        containing a quote or a backslash arrives escaped and a raw-substring
        filter would never see it.

        Scrubbing is counted and recorded once. A hit is not a formatting
        detail — it means the gateway said something it should never have
        said, and the operator should hear about it even though the daemon
        has already made it harmless.
        """
        value = _as_text(text)
        scrubbed = self._redacted(value)
        if scrubbed == value:
            return value
        with self._lock:
            self._replies_scrubbed += 1
        self._record(
            APP_REPLY_SECRET_SCRUBBED,
            "a secret came back inside a model reply and was removed",
            once=True,
        )
        return scrubbed

    def _redacted(self, value: str) -> str:
        """*value* with every form of the daemon's secrets replaced; nothing counted.

        :meth:`_scrub_reply` counts and records a hit; live text (d5) is re-scrubbed on
        every snapshot of the same words, so it uses this and the reply counts once."""
        if not value or not self._secret_forms:
            return value
        for form in self._secret_forms:
            if form in value:
                value = value.replace(form, REPLY_REDACTED)
        return value

    def _scrubbing_summariser(self) -> Optional[Callable[[list[dict[str, Any]]], str]]:
        """The injected summariser, with its answer scrubbed on the way out.

        Wrapped here rather than at the call site because
        :meth:`embodiment.session.Session.close` takes the summariser and
        writes what it returns straight into the private store — there is no
        later point at which this module sees that text.
        """
        summarise = self._summarise
        if summarise is None:
            return None

        def scrubbed(messages: list[dict[str, Any]]) -> str:
            return self._scrub_reply(summarise(messages))

        return scrubbed

    def _fold(self, source: str, record: Any, *, once: bool = False) -> None:
        """Record a sibling module's own degradation, keeping its own code."""
        folded = fold_degradation(record, source=source)
        self._record(folded["code"], folded["reason"], source=folded["source"], once=once)

    def _publish(self, kind: str, data: dict[str, Any]) -> None:
        """Publish one event. A publish failure is recorded, never raised."""
        try:
            self._bus.publish(kind, data)
        except Exception as exc:  # noqa: BLE001  # an injected bus is not trusted
            with self._lock:
                self._publish_errors += 1
            self._record(APP_PUBLISH_FAILED, f"{_safe_name(kind)}: {_describe(exc)}", once=True)
