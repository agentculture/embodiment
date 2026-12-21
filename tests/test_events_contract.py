"""Part of the ``test_events`` suite: contract.

Split from ``tests/test_events.py``; helpers in ``tests/_events_support.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from events_cli.core import Envelope

from embodiment.contract import ModelResponse, Task, ToolCall
from embodiment.events import DEFAULT_SOURCE, EVENT_TYPE_PREFIX, EventEmitter
from embodiment.loop import ToolOutcome, run
from tests._events_support import (
    FakeClient,
    _event,
    _stable,
)

# ── 4. stable, meaningful id ─────────────────────────────────────────────────


class TestStableId:
    def test_same_occurrence_same_run_id_produces_the_same_envelope_id(self) -> None:
        client_a = FakeClient()
        client_b = FakeClient()
        emitter_a = EventEmitter(client_factory=lambda: client_a, run_id="run-x")
        emitter_b = EventEmitter(client_factory=lambda: client_b, run_id="run-x")
        emitter_a(_event(kind="step", step_index=3))
        emitter_b(_event(kind="step", step_index=3))
        assert client_a.published[0][0].id == client_b.published[0][0].id

    def test_different_step_index_produces_a_different_id(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="run-x")
        emitter(_event(kind="step", step_index=1))
        emitter(_event(kind="step", step_index=2))
        ids = [envelope.id for envelope, _topic in client.published]
        assert ids[0] != ids[1]

    def test_different_run_id_produces_a_different_id(self) -> None:
        client_a = FakeClient()
        client_b = FakeClient()
        EventEmitter(client_factory=lambda: client_a, run_id="run-a")(
            _event(kind="step", step_index=1)
        )
        EventEmitter(client_factory=lambda: client_b, run_id="run-b")(
            _event(kind="step", step_index=1)
        )
        assert client_a.published[0][0].id != client_b.published[0][0].id

    def test_different_kind_produces_a_different_id(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="run-x")
        emitter(_event(kind="step", step_index=1))
        emitter(_event(kind="hook", step_index=1))
        ids = [envelope.id for envelope, _topic in client.published]
        assert ids[0] != ids[1]

    def test_kinds_with_no_stable_counter_fall_back_to_ordinal(self) -> None:
        # "phase" carries no step_index/model_turns; two distinct phase events
        # from the SAME emitter still get distinct ids (via the ordinal), and
        # the id is well-formed either way.
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="run-x")
        emitter(_event(kind="phase", detail="thinking"))
        emitter(_event(kind="phase", detail="thinking"))
        ids = [envelope.id for envelope, _topic in client.published]
        assert ids[0] != ids[1]

    def test_id_is_well_formed_for_the_real_envelope_grammar(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="run-x")
        emitter(_event(kind="degradation", step_index=1))
        envelope, _topic = client.published[0]
        # Round-trips through the REAL validator without raising.
        Envelope.from_dict(envelope.to_dict())


# ── 5. real envelope + topic contract ───────────────────────────────────────


class TestEnvelopeAndTopicContract:
    def test_publishes_a_real_valid_envelope(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="run-x")
        emitter(_event(kind="step", detail="read_file", step_index=2, ok=True))
        envelope, topic = client.published[0]
        assert isinstance(envelope, Envelope)
        assert envelope.type == f"{EVENT_TYPE_PREFIX}step"
        assert envelope.run_id == "run-x"
        assert envelope.data["detail"] == "read_file"
        assert envelope.data["step_index"] == 2
        assert envelope.data["ok"] is True
        # The topic came from the REAL canonical mapping, not a hand-rolled string.
        assert topic == "events/embodiment/step"

    def test_detail_is_defensively_truncated(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client)
        emitter(_event(kind="turn", detail="x" * 10_000))
        envelope, _topic = client.published[0]
        assert len(envelope.data["detail"]) <= 500

    def test_source_defaults_when_no_identity_configured(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client)
        emitter(_event())
        assert emitter.source == DEFAULT_SOURCE
        assert client.published[0][0].source == DEFAULT_SOURCE

    def test_explicit_source_wins_outright(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, source="agent://builder")
        emitter(_event())
        assert emitter.source == "agent://builder"
        assert client.published[0][0].source == "agent://builder"

    def test_source_resolves_from_repo_path_identity(self, tmp_path: Path) -> None:
        repo = tmp_path / "consuming-rig"
        repo.mkdir()
        (repo / "culture.yaml").write_text("nick: gwen\n", encoding="utf-8")
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, repo_path=repo)
        assert emitter.source == "agent://gwen"
        emitter(_event())
        assert client.published[0][0].source == "agent://gwen"

    def test_repo_path_with_no_resolvable_identity_falls_back_to_default(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "no-identity-rig"
        repo.mkdir()
        emitter = EventEmitter(repo_path=repo)
        assert emitter.source == DEFAULT_SOURCE

    def test_run_id_defaults_to_a_fresh_value_per_instance(self) -> None:
        a = EventEmitter()
        b = EventEmitter()
        assert a.run_id != b.run_id
        assert a.run_id  # non-empty

    def test_run_id_explicit_override_is_respected(self) -> None:
        emitter = EventEmitter(run_id="my-run-42")
        assert emitter.run_id == "my-run-42"

    def test_every_event_from_one_emitter_shares_its_run_id(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="shared-run")
        emitter(_event(kind="step", step_index=1))
        emitter(_event(kind="step", step_index=2))
        assert all(env.run_id == "shared-run" for env, _t in client.published)

    def test_topic_mapping_matches_every_loop_kind(self) -> None:
        kinds = ("turn", "step", "hook", "phase", "degradation", "operator", "exit")
        for i, kind in enumerate(kinds):
            client = FakeClient()
            emitter = EventEmitter(client_factory=lambda c=client: c, run_id=f"run-{i}")
            emitter(_event(kind=kind))
            assert client.published[0][1] == f"events/embodiment/{kind}"


# ── 6. real loop.run() integration ──────────────────────────────────────────


class TestLoopIntegration:
    """Wire :class:`EventEmitter` as a real ``observer=`` on a real drive."""

    def _task(self) -> Task:
        return Task(id="t1", repo_path="/repo", instruction="do the thing")

    class _Executor:
        def __init__(self) -> None:
            self.calls = 0

        def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
            self.calls += 1
            if name == "finish":
                return ToolOutcome(result="done", finished=True, finish_summary="all done")
            return ToolOutcome(result="read some file")

        def _complete(self, messages: list[dict[str, Any]]) -> ModelResponse:
            if any(m.get("role") == "tool" for m in messages):
                return ModelResponse(
                    content="", tool_calls=[ToolCall(id="c2", name="finish", arguments={})]
                )
            return ModelResponse(
                content="", tool_calls=[ToolCall(id="c1", name="read_file", arguments={})]
            )

    def test_emitter_plugs_in_as_observer_without_changing_the_result(self) -> None:
        exec_a = self._Executor()
        baseline = run(exec_a._complete, self._task(), executor=exec_a, max_steps=5)

        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="drive-1")
        exec_b = self._Executor()
        with_events = run(
            exec_b._complete, self._task(), executor=exec_b, max_steps=5, observer=emitter
        )

        assert _stable(baseline.result.to_dict()) == _stable(with_events.result.to_dict())
        assert baseline.exit_reason == with_events.exit_reason
        # But the emitter genuinely saw and published real loop activity.
        assert len(client.published) > 0
        kinds = {env.type for env, _topic in client.published}
        assert f"{EVENT_TYPE_PREFIX}step" in kinds
        assert f"{EVENT_TYPE_PREFIX}exit" in kinds

    def test_every_published_envelope_round_trips_through_the_real_validator(self) -> None:
        client = FakeClient()
        emitter = EventEmitter(client_factory=lambda: client, run_id="drive-2")
        executor = self._Executor()
        run(executor._complete, self._task(), executor=executor, max_steps=5, observer=emitter)
        assert client.published  # the drive actually produced events
        for envelope, _topic in client.published:
            # Raises on any contract violation; also proves JSON round-trip.
            Envelope.from_dict(json.loads(envelope.to_json()))

    def test_a_dead_broker_degrades_once_across_a_real_multi_step_drive(self) -> None:
        client = FakeClient(ok=False)
        emitter = EventEmitter(client_factory=lambda: client, run_id="drive-3")
        executor = self._Executor()
        run(executor._complete, self._task(), executor=executor, max_steps=5, observer=emitter)
        assert len(emitter.degradations) == 1
        assert len(client.published) == 1  # disabled after the first attempt
