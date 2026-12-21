"""embodiment.daemon.app_dx_library — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The library lane's guard, worker and reading. Split out of :mod:`embodiment.daemon.app` to keep
each file under 400 lines: the methods moved here unchanged and reach the rest of the app
through ``self``.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.daemon import reading as daemon_reading
from embodiment.daemon import todos as todos_module
from embodiment.daemon.app_codes import _describe
from embodiment.daemon.app_facade import facade
from embodiment.daemon.app_lanes import APP_ARRIVAL_GUARDED_WRITE
from embodiment.daemon.app_library import (
    APP_LIBRARY_DEGRADED,
    APP_LIBRARY_GUARDED_WRITE,
    APP_LIBRARY_UNAVAILABLE,
    APP_TODOS_DEGRADED,
    LIBRARY_CATALOG_INTERVAL_S,
    LIBRARY_CATCH_UP_S,
    LibraryItemUnknown,
    _LibraryDue,
)
from embodiment.daemon.app_sources import _library_code, reader_anchor, user_turn_asks
from embodiment.library import tools as library_tools
from embodiment.library.client import LibraryError
from embodiment.library.document import Document
from embodiment.library.todo_source import UNAVAILABLE as TODOS_UNAVAILABLE


class _LibraryMixin:
    """DaemonApp: the library lane's guard, worker and reading."""

    def _todos_available(self) -> bool:
        """The to-do tools are bound when the library is: the to-dos are its items."""
        return self._todo_source is not None

    def _operator_asks_to_mark(self) -> bool:
        """set_todo_done's guard: the operator's own words in this typed turn ask (d16)."""
        turn = self._text_turn_here()
        if turn is not None and turn.mesh_inbound is not None:
            return False  # an agent's words are never the operator's (c14)
        if self._arrival_turn_here() is not None:
            self._refuse_in_arrival_turn("set_todo_done")
            return False
        asked = turn is not None and todos_module.user_asks_to_mark(turn.query)
        if not asked and turn is not None and self._arrival_turns.carries(turn):
            self._record(
                APP_ARRIVAL_GUARDED_WRITE,
                "set_todo_done: an arrival's text was in context and the operator did not ask",
            )
        return asked

    def _conversations_in_play(self) -> set[str]:
        """The live conversation and the one this turn continues: never searched (d8)."""
        ids = {getattr(self._session, "session_id", None)}
        turn = self._text_turn_here()
        ids.add(getattr(turn, "conversation", None))
        return {i for i in ids if i}

    def live_turn_held(self) -> bool:
        """The to-do check's gate: True while a live turn holds the conversation.

        A voice turn in flight or queued, a typed turn holding the conversation, or
        the speaker still playing. Never raises.
        """
        with self._lock:
            if self._turns_in_flight > 0 or self._typed_in_flight > 0:
                return True
            if self._turn_queue.qsize() > 0:
                return True
            endpoint = self._ear_endpoint
        try:
            return bool(endpoint is not None and endpoint.playing)
        except Exception:  # noqa: BLE001  # an endpoint fault is recorded on its own path
            return False

    def _library_guard(self, tool: str, *spans: str) -> bool:
        """c31: True (refuse) when library text is in this turn's context and the
        operator's own words in the current user turn do not ask for this write.

        The span checked is the first non-blank of *spans* — the fact, else the id.

        Only a typed turn carries a collector, so a voice turn is never guarded (it
        has no library text). Counted and recorded with the tool's name only.
        """
        span = next((s.strip() for s in spans if s.strip()), "")
        turn = self._text_turn_here()
        collector = turn.collector if turn is not None else None
        if not span or collector is None or not collector.library_text_in_context:
            # No span: the tool's own checks refuse it (``bad-id``); not a guard case.
            return False
        if user_turn_asks(turn.query, tool, span):
            return False
        with self._lock:
            self._library_guarded_writes += 1
            guarded = self._library_guarded_writes
        self._record(
            APP_LIBRARY_GUARDED_WRITE,
            f"{tool}: library text was in context and the user turn did not ask (#{guarded})",
        )
        return True

    def _start_library_worker(self) -> None:
        """The library worker: the to-do check and the catalog listing, each on its clock.

        Not a sync (embodiment#107): nothing is downloaded, extracted or embedded; one
        metadata ``list_items`` per catalog interval and the to-do source's own reads.
        """
        lane = self._library
        if lane is None:
            return
        thread = threading.Thread(
            target=self._library_worker, name="embodiment-library", daemon=True
        )
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001  # no worker: the catalog stays as listed
            self._record(APP_LIBRARY_UNAVAILABLE, f"library worker: {_describe(exc)}")
            return
        self._library_thread = thread

    def _library_worker(self) -> None:
        """A to-do check and a catalog listing now, then each on its own clock, until close."""
        lane = self._library
        due = _LibraryDue()
        while lane is not None and not lane.stop.is_set():
            wait = self._library_step(due, time.monotonic)
            lane.stop.wait(max(0.01, wait))

    def _library_step(self, due: "_LibraryDue", now: Callable[[], float]) -> float:
        """Run what is due on the library worker; return the seconds until the next.

        Two clocks on one thread (s22): the to-do check every ``todo_interval_s``
        (c8) and the catalog listing every ``interval_s``. One thread, so they never
        overlap. A check a live turn deferred comes back after :data:`LIBRARY_CATCH_UP_S`.
        """
        lane = self._library
        if lane is None:
            return LIBRARY_CATALOG_INTERVAL_S
        todo_interval = float(lane.todo_interval_s)
        if self._todo_source is not None and now() >= due.todo:
            ran = self._todo_check()
            due.todo = now() + (todo_interval if ran else min(LIBRARY_CATCH_UP_S, todo_interval))
        if not lane.stop.is_set() and now() >= due.catalog:
            self._catalog_tick()
            due.catalog = now() + float(lane.interval_s)
        nxt = due.catalog if self._todo_source is None else min(due.catalog, due.todo)
        return max(0.0, nxt - now())

    def _todo_check(self) -> bool:
        """ONE to-do check (c8): read the library's to-do items, then reconcile the
        marks and re-send the ones still due (c21). Never raises.

        Returns False when a live turn held the conversation: nothing was read and
        the worker comes back soon. Marks are reconciled ONLY after a check that read
        every item: :meth:`TodoStates.reconcile` drops a mark whose line is absent,
        and a line is not absent because the library was down.
        """
        source = self._todo_source
        if source is None:
            return True
        if self.live_turn_held():
            with self._lock:
                self._todo_checks_deferred += 1
            return False
        try:
            checked = source.check()
        except Exception as exc:  # noqa: BLE001  # the source promises not to; say so anyway
            checked = {"available": False, "code": TODOS_UNAVAILABLE}
            safe_reason.describe_exception(exc)
        if not checked.get("available"):
            code = str(checked.get("code") or TODOS_UNAVAILABLE)
            if self._todos_down != code:
                self._todos_down = code
                reason = f"to-do check: {safe_reason.safe_label(code)}"
                self._record(APP_TODOS_DEGRADED, reason, source="todos")
            return True
        if self._todos_down is not None:
            self._todos_down = None
            self._publish("state", {"component": "todos", "status": "online"})
        lines = [line for group in source.groups() for line in group["lines"]]
        self._note_unreadable_item(checked.get("code"))
        complete = bool(checked.get("complete", True))
        _shown, due, _counters = self._todo_states.reconcile(lines, prune=complete)
        self._todos_loaded = True
        self._resend_due(due)
        return True

    def _note_unreadable_item(self, item_code: Any) -> None:
        """Record an unreadable to-do item once per code; the others are still served
        (code review of #109)."""
        if item_code and item_code != self._todos_item_code:
            reason = f"to-do item unreadable: {safe_reason.safe_label(str(item_code))}"
            self._record(APP_TODOS_DEGRADED, reason, source="todos")
        self._todos_item_code = str(item_code) if item_code else None

    def _resend_due(self, due: list[dict]) -> None:
        """Publish a ``todo`` event for each mark still waiting for the library."""
        if not due:
            return
        items = {item["id"]: item for item in self._todo_flat()}
        for mark in due:
            item = items.get(mark["id"])
            if item is not None:
                self._publish_todo(item, mark["done"], mark["at"], mark["by"])
                with self._lock:
                    self._todo_resends_published += 1

    def _catalog_tick(self) -> Optional[str]:
        """ONE catalog listing; its fault recorded once per transition. Never raises.

        Returns the listing's fixed code, or ``None`` when it was read.
        """
        lane = self._library
        if lane is None:
            return None
        code = lane.catalog.refresh()
        if not lane.stop.is_set():
            self._library_outcome("catalog", code)
        return code

    def _library_outcome(self, part: str, code: Optional[str]) -> None:
        """Record a library *part*'s fault on the transition into it; say when it
        recovers. One record per transition, never one per failed call (C3)."""
        with self._lock:
            before = self._library_faults.get(part)
            if code is None:
                self._library_faults.pop(part, None)
            else:
                self._library_faults[part] = code
        if code is None:
            if before is not None:
                self._publish("state", {"component": "library", "status": "online", "part": part})
            return
        if code != before:
            reason = f"library {part}: {safe_reason.safe_label(code)}"
            self._record(APP_LIBRARY_DEGRADED, reason, source="library")

    def _recorded_documents(self, item_id: Any) -> Document:
        """The lane's document provider, its library faults recorded (an unknown item
        is not one: nothing was asked of the library)."""
        lane = self._library
        if lane is None:
            raise LibraryItemUnknown(str(item_id))
        try:
            document = lane.documents(item_id)
        except LibraryError as exc:
            self._library_outcome("documents", _library_code(exc))
            raise
        self._library_outcome("documents", None)
        return document

    def _reading_document(self, item_id: Any) -> Document:
        """The reader's provider: the lane's documents, in the reader's own exceptions.

        An item not in the catalog is *gone* when it had a saved position and *not found*
        otherwise; a catalog never listed says nothing about the item, so it is
        unavailable; a library failure is unavailable."""
        lane = self._library
        positions = self._reading_positions
        if lane is None:
            raise daemon_reading.ItemUnavailable()
        try:
            return self._recorded_documents(item_id)
        except LookupError:
            if lane.catalog.items() is None:
                raise daemon_reading.ItemUnavailable() from None
            if positions is not None and positions.get(str(item_id)) is not None:
                raise daemon_reading.ItemGone() from None
            raise daemon_reading.ItemNotFound() from None
        except LibraryError:
            raise daemon_reading.ItemUnavailable() from None

    def _reading_listed(self, item_id: str) -> Optional[bool]:
        """Is *item_id* in the catalog: a lookup, never a /text fetch (``None`` when the
        catalog has not been listed yet, which says nothing about the item)."""
        lane = self._library
        if lane is None or lane.catalog.items() is None:
            return None
        return lane.catalog.meta(item_id) is not None

    def _reading_list(self) -> dict[str, Any]:
        """``Controls.reading_list``: the saved positions, ``gone`` flagged."""
        reader = self._reader
        return {"positions": reader.listing() if reader is not None else []}

    def _reading_status(self) -> dict[str, Any]:
        reader = self._reader
        positions = self._reading_positions
        if reader is None or positions is None:
            return {"configured": False}
        counters = reader.counters()
        return {
            "configured": True,
            **counters,
            "served": counters["units_served"],
            "heard": counters["units_heard"],
            "refused": counters["heard_refused"],
            "positions": len(positions.all()),
            "save_failures": positions.save_failures,
            "unreadable": positions.unreadable,
        }

    def _anchored(self, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """*sources* with each retrieved passage's reader anchor (h3); see
        :meth:`_anchor_for`. Sources that are not retrieved passages pass unchanged."""
        if self._library is None:
            return sources
        started = time.monotonic()
        out = []
        for source in sources:
            sha = str(source.get("chunk_sha") or "")
            item_id = str(source.get("item_id") or "")
            if not sha or not item_id or source.get("source") != library_tools.LIBRARY_SOURCE:
                out.append(source)
                continue
            out.append({**source, "anchor": self._anchor_for(item_id, sha, started)})
        return out

    def _anchor_for(self, item_id: str, chunk_sha: str, started: float) -> str:
        """The reader anchor of a retrieved passage: the first paragraph of its item's
        ``/text`` that matches the chunk's own text (the matching ``read_passage``
        uses), else ``""`` so the reader opens at the item's start. A document not
        cached is fetched only within :data:`LIBRARY_ANCHOR_BUDGET_S` of *started*.
        Never raises."""
        lane = self._library
        chunk = lane.chunks.get((item_id, chunk_sha)) if lane is not None else None
        if lane is None or not chunk:
            return ""
        document = lane.documents.cached(item_id)
        remaining = facade().LIBRARY_ANCHOR_BUDGET_S - (time.monotonic() - started)
        if document is None and remaining > 0:
            document = self._document_within(item_id, remaining)
        return reader_anchor(document, chunk) if document is not None else ""

    def _document_within(self, item_id: str, timeout_s: float) -> Optional[Document]:
        """The item's document if it arrives within *timeout_s*, else ``None`` (code review
        of #110: the budget was checked only before a fetch, so one fetch could run on the
        client's whole deadline past it, and LIBRARY_SEARCH_BOUND_S did not bound the
        route). The fetch runs on a daemon thread and, if late, still fills the cache."""
        got: dict[str, Any] = {}
        done = threading.Event()

        def fetch() -> None:
            try:
                got["document"] = self._recorded_documents(item_id)
            except Exception as exc:  # noqa: BLE001  # recorded there; no anchor: item's start
                got["error"] = safe_reason.describe_exception(exc)
            finally:
                done.set()

        threading.Thread(target=fetch, name="library-anchor", daemon=True).start()
        done.wait(timeout_s)
        document = got.get("document")
        return document if isinstance(document, Document) else None
