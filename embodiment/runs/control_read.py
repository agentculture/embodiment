"""The run controls' reads (moved from :mod:`embodiment.runs.control`)."""

from __future__ import annotations

from typing import Any, Optional

from embodiment.runs import history
from embodiment.runs.client import CoreRefused
from embodiment.runs.control_common import (
    _HIDDEN_VIEW,
    K_STATE,
    MAX_LABEL_CHARS,
    MAX_TASK_CHARS,
    _failed,
    _text,
    pending_of,
    refusal,
)
from embodiment.runs.lane import REFUSE_NO_RUN, code_of


class _ControlRead:
    """List, show and the events of a run."""

    # -- reading ------------------------------------------------------------------------
    def _row(self, run: Any, core_run: Optional[dict[str, Any]]) -> dict[str, Any]:
        """One run: the book's view (no token, no key) and, when the core answered, its state
        and pending questions. Built field by field, never by passing the core's object on."""
        row = {k: v for k, v in run.view().items() if k not in _HIDDEN_VIEW}
        questions = pending_of(core_run)
        for question in questions:
            self._see(run.run_id, question["id"])
        core = core_run if isinstance(core_run, dict) else {}
        row.update(
            core_state=_text(core.get(K_STATE), MAX_LABEL_CHARS) or None,
            harness=_text(core.get("harness"), MAX_LABEL_CHARS) or None,
            task=_text(core.get("task"), MAX_TASK_CHARS) or None,
            pending_questions=questions,
            waiting=len(questions),
        )
        return row

    def list_runs(self) -> dict[str, Any]:
        """The runs of the book, newest first, each with the core's state and questions."""
        runs = [r for r in self._book.all() if r.run_id]
        runs.sort(key=lambda r: r.created_at, reverse=True)
        agent = self._lane.config.agent_id
        call = self._lane.call_core(lambda c: c.list_runs(agent_id=agent, limit=200), reader=True)
        listed = call.value.get("runs") if isinstance(call.value, dict) else None
        by_id = {r["id"]: r for r in listed or [] if isinstance(r, dict) and "id" in r}
        core = "ok" if call.error is None and not call.timed_out else "unavailable"
        return {
            "ok": True,
            "core": core,
            "runs": [self._row(r, by_id.get(r.run_id)) for r in runs],
        }

    def show(self, run_id: str) -> dict[str, Any]:
        """One run: its row, from the book and the core. The core down is ``core`` only."""
        run = self._book.get(run_id) if isinstance(run_id, str) else None
        if run is None or not run.run_id:
            return refusal(REFUSE_NO_RUN, 404)
        call = self._lane.call_core(lambda c: c.show(run.run_id), reader=True)
        core_run = call.value if isinstance(call.value, dict) else None
        gone = isinstance(call.error, CoreRefused) and code_of(call.error) == "not_found"
        core = "unavailable"
        if gone:
            core = "gone"
        elif core_run is not None:
            core = "ok"
        return {"ok": True, "core": core, "run": self._row(run, core_run)}

    def events(self, run_id: str) -> dict[str, Any]:
        """One run's History: its newest events, projected (:mod:`embodiment.runs.history`).

        One bounded read on the lane's deadline: the run's cursor, then the window after it.
        Unknown to the book: ``run-refused-no-run``; the core down or slow, a declared
        refusal; the core without the run, its own refusal."""
        run = self._book.get(run_id) if isinstance(run_id, str) else None
        if run is None or not run.run_id:
            return refusal(REFUSE_NO_RUN, 404)

        started_after: list[int] = [0]

        def read(client: Any) -> Any:
            shown = client.show(run.run_id)
            after = history.window_start(shown.get("cursor") if isinstance(shown, dict) else None)
            started_after[0] = after
            return client.read_events(run.run_id, after, history.WINDOW)

        call = self._lane.call_core(read, reader=True)
        failed = _failed(call)
        if failed is not None:
            return failed
        page = call.value if isinstance(call.value, dict) else {}
        events, truncated = history.project_events(page.get("events"), read_after=started_after[0])
        return {
            "ok": True,
            "core": "ok",
            "run_id": run.run_id,
            "events": events,
            "truncated": truncated,
        }
