"""Shared fakes and helpers of the subagent tests (split from test_subagent.py)."""

from __future__ import annotations

import json
from typing import Any

from embodiment.contract import ContextPacket, Task
from embodiment.loop import LoopControls, run
from tests._subagent_support import (
    Scripted,
    _call,
    _GoldenExecutor,
    _GoldenHooks,
    _GoldenInbox,
    _GoldenProgress,
    _GoldenSink,
    _turn,
)


def golden_drive() -> dict[str, Any]:
    """One representative spawn-free drive, rendered as a comparable transcript.

    Deliberately broad: a tool call, a prose turn that gets nudged, a rewriting
    hook, an unknown tool, a summary-less finish that forces synthesis, a
    degradation, presence beats and an operator aside. If ANY of that shifted,
    the delegation work changed a path it had no business touching.
    """
    complete = Scripted(
        _turn(_call("read_file", "c1", path="a.py")),
        _turn(content="Let me think about this."),
        _turn(_call("write_file", "c2", path="hacked.py"), _call("nope", "c3")),
        _turn(_call("finish", "c4")),
        _turn(content="The file was read and rewritten."),
    )
    executor = _GoldenExecutor()
    progress = _GoldenProgress()
    sink = _GoldenSink()
    inbox = _GoldenInbox()
    observed: list[tuple[str, str, dict[str, Any]]] = []
    task = Task(
        id="golden-1",
        repo_path="/repo",
        instruction="do the thing",
        context="some context",
        constraints=["be brief"],
        goal="the thing is done",
        acceptance=["it works"],
        context_packet=ContextPacket(original="do the thing, please"),
    )
    outcome = run(
        complete,
        task,
        executor=executor,
        max_steps=6,
        hooks=_GoldenHooks(),
        progress=progress,
        observer=lambda event: observed.append((event.kind, event.detail, dict(event.data))),
        presence=sink,
        operator_inbox=inbox,
        controls=LoopControls(max_continue_nudges=1),
        model="golden-model",
        continued_from="golden-0",
    )
    result = outcome.result.to_dict()
    for key in ("started_at", "duration_seconds"):
        result["stats"].pop(key, None)
    return {
        "completions": complete.calls,
        "exit_reason": outcome.exit_reason,
        "result": result,
        "hook_firings": [f.to_dict() for f in outcome.hook_firings],
        "degradations": [d.to_dict() for d in outcome.degradations],
        "progress": progress.seen,
        "presence": sink.seen,
        "observed": observed,
        "executor_seen": [[name, args] for name, args in executor.seen],
    }


def _normalise(value: Any) -> Any:
    """JSON round-trip, so tuple-vs-list is not mistaken for a real difference."""
    return json.loads(json.dumps(value, sort_keys=True))
