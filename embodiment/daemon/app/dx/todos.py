"""embodiment.daemon.app.dx.todos — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The library's routes, the todos and the library status. Split out of
:mod:`embodiment.daemon.app` to keep each file under 400 lines: the methods moved here
unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from embodiment import memory as memory_module
from embodiment.daemon.app.codes import _finite_or_none, _safe_name
from embodiment.daemon.app.library import (
    APP_TODO_NOT_SAVED,
    LIBRARY_SEARCH_LIMIT,
    LIBRARY_UNAVAILABLE_CODE,
    _catalog_meta,
    _text_or_empty,
    _TodosUnavailable,
)
from embodiment.daemon.app.sources import _catalog_entry, _RecordedRetrieve, paragraph_anchor
from embodiment.daemon.app.status import _probe
from embodiment.daemon.history import STAMP_RECEIVED, stamp, stamps
from embodiment.daemon.todos import BY_OPERATOR, valid_todo_id
from embodiment.http import server as server_module
from embodiment.library.checklist import parse_group, recording_id_of
from embodiment.library.client import LibraryError
from embodiment.library.markdown import clean_text as markdown_clean_text
from embodiment.library.todo_source import UNAVAILABLE as TODOS_UNAVAILABLE


class _TodosMixin:
    """DaemonApp: the library's routes, the todos and the library status."""

    def _library_list(self) -> dict[str, Any]:
        """``Controls.library_list``: the last catalog the worker listed, never a live GET.

        Before any listing has succeeded the route answers 503 ``library_unavailable``.
        While the latest listing failed it serves the last good list, with ``listed_at``
        and ``stale`` (the failure's code): a page loaded in that window used to get no
        items at all for up to a listing interval (code review of #110).
        """
        lane = self._library
        if lane is None:
            return {"items": []}
        items = lane.catalog.items()
        if items is None:
            return {"items": [], "code": LIBRARY_UNAVAILABLE_CODE}
        answer: dict[str, Any] = {
            "items": [_catalog_entry(item) for item in items],
            "listed_at": _finite_or_none(lane.catalog.listed_at),
        }
        if lane.catalog.down is not None:
            answer["stale"] = str(lane.catalog.down)
        return answer

    def _library_get(self, item_id: int) -> Optional[dict[str, Any]]:
        """``Controls.library_get``: one item's paragraphs from the library's ``/text``
        (document.py), each with its reader anchor; ``None`` for an item not in the
        catalog, 503 ``library_unavailable`` when the library cannot answer."""
        lane = self._library
        if lane is None:
            return None
        meta = lane.catalog.meta(item_id)
        if meta is None:
            if lane.catalog.items() is None:
                return {"code": LIBRARY_UNAVAILABLE_CODE}  # never listed: not "no such item"
            return None
        try:
            document = self._recorded_documents(item_id)
        except LookupError:
            return None
        except LibraryError:
            return {"code": LIBRARY_UNAVAILABLE_CODE}
        return {
            "item": {
                **_catalog_meta(meta),
                "author": _text_or_empty(getattr(meta, "author", "")),
            },
            "passages": [
                {
                    "anchor": paragraph_anchor(s, p),
                    "heading": _text_or_empty(section.heading),
                    "text": paragraph,
                    "start_s": None,
                    "end_s": None,
                    "speaker": "",
                }
                for s, section in enumerate(document.sections)
                for p, paragraph in enumerate(section.paragraphs)
            ],
        }

    def _library_search(self, query: str) -> dict[str, Any]:
        """``Controls.library_search``: one retrieve call (the library's own index), each
        hit with its catalog date and reader anchor; 503 when retrieve fails."""
        lane = self._library
        if lane is None:
            return {"hits": []}
        try:
            passages = _RecordedRetrieve(self, lane.retrieve).retrieve(query, LIBRARY_SEARCH_LIMIT)
        except LibraryError:
            return {"hits": [], "code": LIBRARY_UNAVAILABLE_CODE}
        started = time.monotonic()
        hits = []
        for passage in passages:
            item_id = str(passage.item_id)
            lane.chunks[(item_id, str(passage.chunk_sha))] = str(passage.text)
            meta = lane.catalog.meta(item_id)
            hits.append(
                {
                    "item_id": item_id,
                    "title": _text_or_empty(passage.title),
                    "kind": _text_or_empty(passage.kind),
                    "created_at": _catalog_meta(meta)["created_at"] if meta is not None else "",
                    "anchor": self._anchor_for(item_id, str(passage.chunk_sha), started),
                    "heading": "",
                    "text": _text_or_empty(passage.text),
                    "score": round(float(passage.score), 4),
                    "start_s": None,
                    "end_s": None,
                    "chunk_no": int(passage.chunk_no),
                    "chunk_sha": str(passage.chunk_sha),
                }
            )
        return {"hits": hits}

    def _todos(self) -> dict[str, Any]:
        """``Controls.todos``: the library's to-do items, one group per item (c4).

        Never a live GET: the page reads what the last to-do check held. With no
        library, or before the first check read every item, or while the source is
        degraded, the answer is a declared code the route refuses with (c22) — an
        empty list would read as "nothing to do".
        """
        source = self._todo_source
        if source is None:
            return {"groups": [], "code": server_module.LIBRARY_NOT_CONFIGURED_CODE}
        if not self._todos_loaded or not source.status().get("available"):
            return {"groups": [], "code": TODOS_UNAVAILABLE}
        return {"groups": self._todo_groups()}

    def _todo_groups(self) -> list[dict[str, Any]]:
        """The held to-do items in ``/api/todos``'s shape, newest item first.

        Each line shows Gwen's pending mark until the library agrees with it, then the
        library's state (:meth:`TodoStates.shown`, read-only: a page load confirms,
        drops and counts nothing).
        """
        source = self._todo_source
        if source is None:
            return []
        groups = []
        for held in source.groups():
            lines = held["lines"]
            title = markdown_clean_text(_text_or_empty(held.get("title")))
            recording = next((r for r in (recording_id_of(x.id) for x in lines) if r), "")
            created = _text_or_empty(held.get("created_at"))
            shown = self._todo_states.shown(lines)
            groups.append(
                {
                    "recording_id": recording,
                    "title": title,
                    "date": parse_group(title, "").date,
                    "items": [
                        {
                            "id": line.id,
                            "text": line.text,
                            "created": created,
                            "done": bool(view["done"]),
                            "done_at": _finite_or_none(view["done_at"]),
                            "done_by": view["done_by"] or None,
                        }
                        for line, view in zip(lines, shown)
                    ],
                }
            )
        return groups

    def _todo_flat(self) -> list[dict[str, Any]]:
        """Every held to-do, flat, with its recording's title and day."""
        return [
            {**item, "recording_id": g["recording_id"], "title": g["title"], "date": g["date"]}
            for g in self._todo_groups()
            for item in g["items"]
        ]

    def _todo_items(self) -> list[dict[str, Any]]:
        """``list_todos``' lines: the same lines the page shows, or a fault, never none.

        A source not read yet, or degraded, raises: the tool reports a failure to the
        model instead of "There are no to-dos" (c22, the operator's page and Gwen's
        list show the same lines).
        """
        source = self._todo_source
        if source is None or not self._todos_loaded or not source.status().get("available"):
            raise _TodosUnavailable(TODOS_UNAVAILABLE)
        return self._todo_flat()

    def _set_todo(self, todo_id: str, done: bool, by: str) -> Optional[dict[str, Any]]:
        """Mark one to-do and tell culture-rules (d16, c5). None: no such to-do.

        The ``todo`` event's ``id`` is the checklist id and its ``recording_id`` the
        Pocket recording id in it, which is what culture-rules' flip rule reads; the
        mark stays Gwen's pending one until the library line agrees (each to-do check
        re-sends it until then, through :meth:`_publish_todo` too).
        """
        item = next((i for i in self._todo_flat() if i["id"] == todo_id), None)
        if item is None:
            return None
        state = self._todo_states.set(todo_id, done, by)
        if state is None:
            self._record(APP_TODO_NOT_SAVED, f"{_safe_name(todo_id)}: state not saved")
            return {**item, "saved": False}
        with self._lock:
            self._todos_marked += 1
        self._publish_todo(item, state["done"], state["at"], by)
        return {**item, "done": state["done"], "done_at": state["at"], "done_by": by}

    def _publish_todo(self, item: Mapping[str, Any], done: bool, at: float, by: str) -> None:
        """The ONE ``todo`` event, for a mark and for each re-send of it (same ``at``)."""
        todo_id = item["id"]
        self._publish(
            "todo",
            {
                "id": todo_id,
                "done": done,
                "at": at,
                "by": by,
                "recording_id": recording_id_of(todo_id) or item.get("recording_id") or "",
                "title": item["title"],
                "date": item["date"],
                "text": item["text"],
                "timestamps": stamps(stamp(STAMP_RECEIVED, at)),
            },
        )

    def _todos_status(self) -> dict[str, Any]:
        """``status.todos`` (c22): what the source read, and what became of the marks."""
        source = self._todo_source
        lane = self._library
        if source is None:
            block: dict[str, Any] = {
                "configured": False,
                "available": False,
                "code": server_module.LIBRARY_NOT_CONFIGURED_CODE,
                "items": 0,
                "lines": 0,
            }
        else:
            block = source.status()
            block["last_check_at"] = _finite_or_none(block.get("last_check_at"))
        with self._lock:
            block.update(
                {
                    "loaded": self._todos_loaded,
                    "check_interval_s": lane.todo_interval_s if lane is not None else None,
                    "checks_deferred": self._todo_checks_deferred,
                    "resends_published": self._todo_resends_published,
                    "marked": self._todos_marked,
                    "save_failures": self._todo_states.save_failures,
                }
            )
        block.update(self._todo_states.counters())
        return block

    def _control_todo_set(self, todo_id: Any, done: Any) -> dict[str, Any]:
        """``Controls.todo_set``: the page's checkbox (by the operator)."""
        if not valid_todo_id(todo_id) or not isinstance(done, bool):
            return {"todo": None, "code": "todo-bad-request"}
        marked = self._set_todo(todo_id, done, BY_OPERATOR)
        if marked is None:
            return {"todo": None, "code": "todo-unknown"}
        return {"todo": marked, "code": "" if marked.get("saved", True) else "todo-not-saved"}

    def _render_todos(self, items: list[dict[str, Any]]) -> str:
        """To-dos for the prompt: fenced as untrusted (model-written, from transcripts)."""
        turn = self._text_turn_here()
        if turn is not None and turn.collector is not None:
            turn.collector.mark_library_text()
        records = [
            {
                "id": item["id"] or "todo",
                "added_by": "todos",
                "created": item.get("date") or "",
                "text": (
                    f"status: {'done' if item['done'] else 'open'} | "
                    f"recording: {item['title']} ({item['date']})\n{item['text']}"
                ),
            }
            for item in items
        ]
        return memory_module.render_recalled(records, max_chars=600)

    def _settle_status(self) -> dict[str, Any]:
        thread = self._settle_thread
        with self._lock:
            return {
                "settle_watch_running": bool(thread is not None and thread.is_alive()),
                "settled_announced": self._settle_announced,
                "settled_save_failures": self._settle_save_failures,
                "started_new": self._new_conversations,
                "todos_marked": self._todos_marked,
                "todo_save_failures": self._todo_states.save_failures,
                "indexed": self._conversations_indexed,
                "index_failures": self._conversations_index_failures,
                "index_waiting": self._conversations_waiting,
                "searchable": self._conversations is not None,
            }

    def _library_status(self) -> dict[str, Any]:
        """The library block: the live catalog and the retrieve counters (embodiment#107).

        A silent no-op shows as zeros, never as health: ``calls`` and ``calls_ok`` move
        only when retrieve was asked, ``failures_by_code`` only when it failed.
        """
        lane = self._library
        if lane is None:
            return {"configured": False}
        retrieve = _probe(lane.retrieve) or {"unavailable": True}
        catalog = lane.catalog.status()
        thread = self._library_thread
        with self._lock:
            worker = {
                "running": bool(thread is not None and thread.is_alive()),
                "interval_s": lane.interval_s,
                "todo_interval_s": lane.todo_interval_s,
            }
            faults = dict(self._library_faults)
            tool_calls = {
                name: self._library_tool_calls.get(name, 0)
                for name in (
                    "list_todos",
                    "set_todo_done",
                    "search_library",
                    "read_passage",
                    "read_item",
                    "fetch_source",
                    "search_conversations",
                )
            }
        return {
            "configured": True,
            **catalog,
            "last_listed_at": _finite_or_none(catalog.get("last_listed_at")),
            "gets": lane.catalog.gets,
            "calls": int(retrieve.get("calls", 0) or 0),
            "calls_ok": int(retrieve.get("calls_ok", 0) or 0),
            "failures_by_code": dict(retrieve.get("failures_by_code") or {}),
            "last_latency_s": _finite_or_none(retrieve.get("last_latency_s")),
            "documents": lane.documents.status(),
            "faults": faults,
            "worker": worker,
            "tool_calls": tool_calls,
        }
