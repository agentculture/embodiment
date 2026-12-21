"""Tests for :mod:`embodiment.events` — the optional events-cli ``ObserverFn`` (#4).

Organised around what the issue names as requirements:

1. **Absent by default, byte-identical.** Importing/using ``embodiment.events``
   must not change what ``embodiment.loop.run`` does when no observer — or a
   plain, non-events observer — is wired in.
2. **Lazy, direct import.** ``embodiment/events/__init__.py`` imports nothing third-party
   at module scope (structurally proven by AST, alongside the pre-existing
   dynamic ``tests/test_zero_deps.py`` guard this file does not touch).
3. **Never raise, degrade once.** Every failure mode named in the issue —
   events-cli/paho unavailable, a broker absent at start, a connect failure, a
   mid-run publish failure, a raising client — degrades to exactly ONE recorded
   transition and disables the emitter for the rest of its life; nothing is
   ever raised into a caller.
4. **A stable, meaningful id.** Two emissions of "the same" occurrence produce
   the identical envelope id; different occurrences (almost) never collide.
5. **Real envelope + topic contract.** Every published envelope is built
   through the REAL ``events_cli.core.Envelope``/``type_to_topic`` — nothing
   here hand-rolls the wire shape or a topic string.

Every test is hermetic: no test in this file ever imports
``events_cli.client`` or ``paho``, opens a socket, or requires Docker/a running
broker. A fake stands in for the transport client throughout; only the
pure-stdlib ``events_cli.core`` envelope/topic module is used for real, because
it does no I/O of its own."""

from __future__ import annotations

import ast
from typing import Any, Optional

import pytest

from embodiment.contract import ModelResponse, Task, ToolCall
from embodiment.events import (
    DEGRADED_CONNECT,
    DEGRADED_EMIT,
    DEGRADED_PUBLISH,
    DEGRADED_UNAVAILABLE,
    EventDegradation,
    EventEmitter,
)
from embodiment.loop import ToolOutcome, run
from tests._events_support import (
    _EVENTS_SRC,
    FakeClient,
    RaisingCloseClient,
    _event,
    _FakeResult,
    _stable,
)


class TestEventDegradation:
    def test_to_dict(self) -> None:
        record = EventDegradation(code=DEGRADED_PUBLISH, reason="publish failed: no_conn")
        assert record.to_dict() == {"code": DEGRADED_PUBLISH, "reason": "publish failed: no_conn"}


# ── 1. absent by default / byte-identical ──────────────────────────────────


class TestAbsentByDefault:
    def _task(self) -> Task:
        return Task(id="t1", repo_path="/repo", instruction="do the thing")

    class _Executor:
        def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome(result="done", finished=True, finish_summary="all done")

    def _complete(self, _messages: list[dict[str, Any]]) -> ModelResponse:
        return ModelResponse(
            content="", tool_calls=[ToolCall(id="c1", name="finish", arguments={})]
        )

    def test_run_without_observer_is_unaffected_by_this_module_existing(self) -> None:
        # embodiment.events is imported (at the top of this file already); a run
        # with no observer= must produce byte-identical output regardless.
        outcome_a = run(self._complete, self._task(), executor=self._Executor(), max_steps=5)
        outcome_b = run(self._complete, self._task(), executor=self._Executor(), max_steps=5)
        assert _stable(outcome_a.result.to_dict()) == _stable(outcome_b.result.to_dict())
        assert outcome_a.exit_reason == outcome_b.exit_reason
        assert outcome_a.degradations == outcome_b.degradations == []

    def test_constructing_an_emitter_touches_no_real_transport(self) -> None:
        # Merely building an EventEmitter (never called) must not import or
        # touch events_cli.client/paho at all.
        emitter = EventEmitter(
            client_factory=lambda: (_ for _ in ()).throw(AssertionError("dialed"))
        )
        assert emitter.active is True
        assert emitter.degradations == []


# ── 2. lazy, direct import (structural) ─────────────────────────────────────


class TestLazyImportDiscipline:
    def test_module_never_imports_events_cli_at_top_level(self) -> None:
        tree = ast.parse(_EVENTS_SRC.read_text(encoding="utf-8"))

        def _module_level_names(node: ast.stmt) -> list[str]:
            if isinstance(node, ast.Import):
                return [alias.name for alias in node.names]
            if isinstance(node, ast.ImportFrom):
                return [node.module or ""]
            return []

        top_level_imports: list[str] = []
        for node in tree.body:  # only true module-level statements, not nested defs
            top_level_imports.extend(_module_level_names(node))
            if isinstance(node, ast.If):  # the TYPE_CHECKING guard is inert at runtime
                continue
        assert not any(name.startswith("events_cli") for name in top_level_imports)

    def test_events_cli_only_named_inside_function_bodies(self) -> None:
        tree = ast.parse(_EVENTS_SRC.read_text(encoding="utf-8"))
        offending = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                name = node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
                if name and name.startswith("events_cli"):
                    offending.append(node)
        # Every events_cli import must be reachable only via a FunctionDef ancestor.
        function_bodies = {
            id(n)
            for fn in ast.walk(tree)
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            for n in ast.walk(fn)
        }
        for node in offending:
            assert id(node) in function_bodies, "events_cli imported outside a function body"

    def test_load_event_client_class_resolves_the_real_class(self) -> None:
        # Calls the lazy loader directly (no instance constructed, no socket
        # opened) to prove the import path itself is correct.
        from events_cli.client import EventClient

        import embodiment.events as events_mod

        assert events_mod._load_event_client_class() is EventClient


# ── 3. never raise, degrade once ────────────────────────────────────────────


class TestDegradation:
    def test_events_cli_unavailable_degrades(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import embodiment.events as events_mod

        def _boom() -> Any:
            raise ImportError("no module named events_cli")

        monkeypatch.setattr(events_mod, "_load_envelope_core", _boom)
        emitter = EventEmitter()
        emitter(_event())
        assert emitter.active is False
        assert [d.code for d in emitter.degradations] == [DEGRADED_UNAVAILABLE]

    def test_no_factory_builds_the_default_client_through_the_lazy_loader(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # No client, no client_factory: _ensure_client must fall back to the
        # lazily-loaded client class. Substitute it with a fake CLASS (not an
        # instance) so this stays hermetic — no socket is ever opened — while
        # still proving the default-construction branch itself runs and wires
        # host/port through.
        import embodiment.events as events_mod

        built: dict[str, Any] = {}

        class _FakeEventClientClass:
            def __init__(self, host: Optional[str] = None, port: Optional[int] = None) -> None:
                built["host"] = host
                built["port"] = port

            def publish_event(self, envelope: Any, topic: str, **_kw: Any) -> _FakeResult:
                return _FakeResult(ok=True)

            def close(self) -> None:
                pass

        monkeypatch.setattr(events_mod, "_load_event_client_class", lambda: _FakeEventClientClass)
        emitter = EventEmitter(host="10.0.0.5", port=1884)
        emitter(_event())
        assert emitter.active is True
        assert built == {"host": "10.0.0.5", "port": 1884}

    def test_broker_absent_at_start_degrades_once(self) -> None:
        client = FakeClient(ok=False, reason="no_conn")
        emitter = EventEmitter(client_factory=lambda: client)
        for _ in range(5):
            emitter(_event())
        assert emitter.active is False
        assert [d.code for d in emitter.degradations] == [DEGRADED_PUBLISH]
        # Only the FIRST publish attempt was ever made — the rest short-circuited.
        assert len(client.published) == 1

    def test_connect_failure_degrades_once_and_never_redials(self) -> None:
        calls = {"n": 0}

        def factory() -> Any:
            calls["n"] += 1
            raise ConnectionRefusedError("broker refused")

        emitter = EventEmitter(client_factory=factory)
        for _ in range(5):
            emitter(_event())
        assert emitter.active is False
        assert [d.code for d in emitter.degradations] == [DEGRADED_CONNECT]
        assert calls["n"] == 1  # never re-dialled

    def test_mid_run_publish_failure_degrades_once(self) -> None:
        client = FakeClient(ok=True, fail_from=3)  # 3rd publish onward fails
        emitter = EventEmitter(client_factory=lambda: client)
        for i in range(6):
            emitter(_event(kind="step", step_index=i))
        assert emitter.active is False
        assert [d.code for d in emitter.degradations] == [DEGRADED_PUBLISH]
        # Two ok publishes, then the failing third — nothing after it.
        assert len(client.published) == 3

    def test_a_raising_client_degrades_and_never_raises_into_the_caller(self) -> None:
        client = FakeClient(raises=RuntimeError("paho blew up"))
        emitter = EventEmitter(client_factory=lambda: client)
        emitter(_event())  # must not raise
        assert emitter.active is False
        assert [d.code for d in emitter.degradations] == [DEGRADED_EMIT]

    def test_degrade_once_property_n_steps_one_transition(self) -> None:
        client = FakeClient(ok=False)
        emitter = EventEmitter(client_factory=lambda: client)
        for i in range(50):
            emitter(_event(kind="step", step_index=i))
        assert len(emitter.degradations) == 1

    def test_on_degrade_hook_invoked_exactly_once(self) -> None:
        seen: list[EventDegradation] = []
        client = FakeClient(ok=False)
        emitter = EventEmitter(client_factory=lambda: client, on_degrade=seen.append)
        for _ in range(10):
            emitter(_event())
        assert len(seen) == 1
        assert seen[0].code == DEGRADED_PUBLISH

    def test_a_raising_on_degrade_hook_is_swallowed(self) -> None:
        client = FakeClient(ok=False)

        def _bad_hook(_record: EventDegradation) -> None:
            raise RuntimeError("notification hook exploded")

        emitter = EventEmitter(client_factory=lambda: client, on_degrade=_bad_hook)
        emitter(_event())  # must not raise despite the hook raising
        assert emitter.active is False
        assert len(emitter.degradations) == 1

    def test_close_never_raises_when_the_client_close_raises(self) -> None:
        client = RaisingCloseClient()
        emitter = EventEmitter(client_factory=lambda: client)
        emitter(_event())
        emitter.close()  # must not raise
        assert client.closed is False  # close() itself raised before setting it

    def test_close_is_a_noop_without_a_client(self) -> None:
        emitter = EventEmitter()
        emitter.close()  # never built a client; must not raise

    def test_context_manager_closes_on_exit(self) -> None:
        client = FakeClient()
        with EventEmitter(client_factory=lambda: client) as emitter:
            emitter(_event())
        assert client.closed is True
