"""Shared fakes, helpers and fixtures for the ``test_daemon_library`` parts (moved unchanged)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from tests._daemon_library_support import FakeLibrary, _build, _item, _library

# ── embodiment#105: the To-dos are the library's kind=todo items ───────────────

REC_A = "5e7a1c00-0000-4000-8000-00000000c0de"


REC_B = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


ID_A1, ID_A2, ID_B1 = f"pocket.{REC_A}.1", f"pocket.{REC_A}.2", f"pocket.{REC_B}.1"


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _checklist(*lines: tuple[str, str, Optional[tuple[float, str]]]) -> bytes:
    """culture-rules' checklist.render, synthetic: one line per (id, text, done)."""
    out = ["# To-dos", "", "Prose that is not a to-do.", "- [ ] a box with no id"]
    for todo_id, text, done in lines:
        if done is None:
            out.append(f"- [ ] {text} <!-- todo:{todo_id} -->")
        else:
            at, by = done
            out.append(f"- [x] {text} <!-- todo:{todo_id} done_at={_iso(at)} by={by} -->")
    return ("\n".join(out) + "\n").encode("utf-8")


LIST_A = _item(59, kind="todo", title="2026-10-23 <b>Vet</b> &amp; milk", sha="a1")


LIST_B = _item(
    61, kind="todo", title="2026-10-24 Deck", sha="b1", created_at="2026-10-24T09:00:00Z"
)


def _todo_library() -> FakeLibrary:
    library = _library()
    library.items[LIST_A] = _checklist(
        (ID_A1, "call the <i>vet</i> &amp; book", None), (ID_A2, "buy milk", None)
    )
    library.items[LIST_B] = _checklist((ID_B1, "send the deck", (1_000.0, "operator")))
    return library


def _todo_h(harness: Any, tmp_path: Path, library: Optional[FakeLibrary] = None, **kw: Any):
    h = _build(harness, tmp_path, library=library or _todo_library(), **kw)
    assert h.app._todo_check() is True
    return h


def _http_get(controls: Any, path: str) -> tuple[int, dict[str, Any]]:
    from embodiment.http import server as s
    from tests._http_server_support import build as build_server

    built = build_server(controls=s.Controls(todos=controls.todos))
    try:
        status, body = built.request("GET", path, hdrs=built.headers())
        return status, json.loads(body)
    finally:
        built.server.shutdown(2.0)
