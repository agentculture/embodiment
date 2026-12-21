"""The voice turn does not wait on recall; the drain worker."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.daemon.state import DaemonState
from embodiment.memory import RoomMemory
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support import _sync_spawn, _t16_harness
from tests._daemon_app_support_fakes import (
    REPLY,
    SPEECH,
    BlockingDrain,
    FakeEndpoint,
    HeldSpawn,
    ScriptedComplete,
)
from tests._daemon_app_support_text import POCKET_TEXT, FakeSemanticMemory, _pocket_record

harness = _support.harness


class TestTheVoiceTurnDoesNotWaitOnRecall:
    """Criterion 3: the reply never waits past the head start; a later recall is an event (d2)."""

    def test_a_reply_is_spoken_while_the_recall_is_still_blocked(self, harness: Any) -> None:
        gate = threading.Event()
        memory = FakeSemanticMemory([_pocket_record()], gate=gate)
        endpoint = FakeEndpoint()
        h = harness(
            memory=memory,
            endpoints=lambda: endpoint,
            lanes=app_module.AppLanes(),  # the real thread spawner
            config=AppConfig(poll_interval_s=0.01, recall_deadline=5.0),
        )
        h.app.attach_ear("host", endpoint)
        done: list[Any] = []
        worker = threading.Thread(target=lambda: done.append(h.app.run_turn(SPEECH)), daemon=True)
        try:
            worker.start()
            worker.join(timeout=5.0)
            assert done, "the voice turn waited on a recall that had not answered"
            assert done[0].spoken == REPLY
            assert endpoint.played, "nothing was spoken while recall was pending"
            assert h.app.status()["recall_events"]["voice"]["pending"] == 1
        finally:
            gate.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if h.app.status()["recall_events"]["voice"]["arrivals"]["dropped"] == 1:
                break
            time.sleep(0.01)
        events = h.app.status()["recall_events"]["voice"]
        assert events["arrivals"]["dropped"] == 1
        # Follow-ups are OFF by default (no calibrated threshold): counted, not spoken.
        assert events["dropped_reasons"] == {"no-threshold": 1}

    def test_a_recall_that_lands_first_reaches_the_reply_prompt(self, harness: Any) -> None:
        # d2: a recall that lands inside the head start feeds the one and only completion,
        # instead of forcing a regeneration (two completions before first audio).
        complete = ScriptedComplete(REPLY)
        h = _t16_harness(harness, memory=FakeSemanticMemory([_pocket_record()]), complete=complete)
        h.app.attach_ear("host", FakeEndpoint())

        result = h.app.run_turn(SPEECH)

        assert result.spoken == REPLY
        assert len(complete.prompts) == 1, "a recall inside the head start cost a second completion"
        assert POCKET_TEXT in complete.prompts[0]
        events = h.app.status()["recall_events"]["voice"]
        assert events["arrivals"]["before_first_sentence"] == 1
        assert events["head_start_hits"] == 1
        timing = h.app.status()["turns"]["recent"][-1]
        assert timing["rendered_ids"] == ["pocket.rec0.fact.0"]

    def test_an_empty_recall_costs_no_second_completion(self, harness: Any) -> None:
        complete = ScriptedComplete(REPLY)
        h = _t16_harness(harness, memory=FakeSemanticMemory([]), complete=complete)
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        assert len(complete.prompts) == 1
        assert h.app.status()["recall_events"]["voice"]["dropped_reasons"] == {"empty": 1}

    def test_a_recall_landing_mid_reply_regenerates_only_the_remainder(self, harness: Any) -> None:
        held = HeldSpawn()
        first = "משפט ראשון. משפט שני. משפט שלישי."
        complete = ScriptedComplete(first, "המשך עם הזיכרון.")
        landed: list[bool] = []

        def synthesize(sentence: str, config: Any) -> bytes:
            if not landed:
                landed.append(True)
                held.land()  # the memory arrives while sentence 1 is being voiced
            return b"\x00\x00"

        h = harness(
            memory=FakeSemanticMemory([_pocket_record()]),
            complete=complete,
            synthesize=synthesize,
            lanes=app_module.AppLanes(recall_spawn=held),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        result = h.app.run_turn(SPEECH)

        replies = [e.data["text"] for e in h.events("reply")]
        assert replies == ["משפט ראשון.", "המשך עם הזיכרון."]
        assert len(complete.prompts) == 2
        assert POCKET_TEXT in complete.prompts[1]
        assert "משפט ראשון." in complete.prompts[1], "the remainder never saw what was said"
        assert result.spoken == "משפט ראשון. המשך עם הזיכרון."
        events = h.app.status()["recall_events"]["voice"]
        assert events["arrivals"]["during_reply"] == 1
        assert events["sentences_dropped"] == 2

    def test_a_late_recall_becomes_one_follow_up_when_the_gates_are_set(self, harness: Any) -> None:
        held = HeldSpawn()
        complete = ScriptedComplete(REPLY, "ועוד דבר מהזיכרון.")
        h = harness(
            memory=FakeSemanticMemory([_pocket_record()], relevance=0.9),
            complete=complete,
            lanes=app_module.AppLanes(recall_spawn=held),
            config=AppConfig(
                poll_interval_s=0.01, follow_up_threshold=0.5, follow_up_window_s=30.0
            ),
        )
        endpoint = FakeEndpoint()
        h.app.attach_ear("host", endpoint)
        h.app.run_turn(SPEECH)
        h.clear()

        held.land()  # after the reply, off the turn thread's critical path

        assert [e.data["text"] for e in h.events("reply")] == ["ועוד דבר מהזיכרון."]
        assert h.app.status()["recall_events"]["voice"]["arrivals"]["follow_up"] == 1

    def test_a_late_recall_while_the_operator_holds_the_floor_is_dropped(
        self, harness: Any
    ) -> None:
        held = HeldSpawn()
        h = harness(
            memory=FakeSemanticMemory([_pocket_record()], relevance=0.9),
            complete=ScriptedComplete(REPLY, "לא אמור להישמע."),
            lanes=app_module.AppLanes(recall_spawn=held),
            config=AppConfig(
                poll_interval_s=0.01, follow_up_threshold=0.5, follow_up_window_s=30.0
            ),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        h.app._on_event(wire.SpeechStarted())
        h.clear()

        held.land()

        assert h.events("reply") == []
        events = h.app.status()["recall_events"]["voice"]
        assert events["dropped_reasons"].get("floor-held") == 1


class TestTheDrainWorker:
    """Criterion 2: pump() drains within a budget, off the pump thread (risk r7)."""

    def test_pump_schedules_a_pass_and_never_waits_on_it(self, harness: Any) -> None:
        drain = BlockingDrain()
        h = harness(lanes=app_module.AppLanes(recall_spawn=_sync_spawn, drain=drain))
        h.app.start()
        try:
            started = time.monotonic()
            h.app.pump()
            assert time.monotonic() - started < 0.5, "pump waited on the drain"
            deadline = time.monotonic() + 5.0
            while not drain.budgets and time.monotonic() < deadline:
                time.sleep(0.01)
            assert drain.budgets, "the worker never ran a pass"
            from embodiment.daemon import drain as drain_module

            assert drain.budgets[0] == pytest.approx(app_module.drain_budget_for(0.01))
            # A 0.01 s heartbeat's half-share (0.005 s) could never START a record.
            assert drain.budgets[0] >= 2 * drain_module.MIN_RECORD_BUDGET_S
            assert app_module.drain_budget_for(0.5) == drain_module.budget_for(0.5)
        finally:
            drain.release.set()

    def test_status_reports_the_inbox(self, harness: Any) -> None:
        drain = BlockingDrain()
        drain.release.set()
        h = harness(lanes=app_module.AppLanes(recall_spawn=_sync_spawn, drain=drain))
        ingest = h.app.status()["ingest"]
        assert ingest["inbox"]["pending"] == 3
        assert "worker" in ingest

    def test_no_drain_reports_none(self, harness: Any) -> None:
        assert harness().app.status()["ingest"] is None

    def test_close_gives_the_drain_a_share_before_memory_and_keeps_the_summary_first(
        self, harness: Any
    ) -> None:
        drain = BlockingDrain()
        drain.release.set()
        memory = FakeSemanticMemory([])
        order = memory.order
        drain.order = order
        summaries: list[str] = []

        def summarise(messages: list[dict[str, Any]]) -> str:
            order.append("summary")
            summaries.append("x")
            return "סיכום."

        h = harness(
            memory=memory,
            summarise=summarise,
            lanes=app_module.AppLanes(recall_spawn=_sync_spawn, drain=drain),
        )
        h.app.start()
        h.app.run_turn(SPEECH)
        order.clear()
        report = h.app.close(deadline=2.0)
        assert order[0] == "summary", order
        assert "drain" in order, order
        assert "memory" in order, order
        assert order.index("drain") < order.index("backfill") < order.index("memory"), order
        assert report.drain_stopped is True
        assert memory.backfill_started == 1

    def test_embedder_and_cache_degradations_reach_the_ledger(self, harness: Any) -> None:
        embedder = SimpleNamespace(transitions=[("offline", "URLError")])
        cache = SimpleNamespace(degradations=["vector cache not persisted: OSError"])
        h = harness(
            lanes=app_module.AppLanes(
                recall_spawn=_sync_spawn, embedder=embedder, vector_cache=cache
            )
        )
        h.app.start()
        h.app.pump()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            codes = h.ledger_codes()
            if "embedder-offline" in codes and app_module.APP_VECTOR_CACHE_DEGRADED in codes:
                break
            time.sleep(0.01)
        codes = h.ledger_codes()
        assert "embedder-offline" in codes
        assert app_module.APP_VECTOR_CACHE_DEGRADED in codes
        h.app.pump()
        time.sleep(0.1)
        assert h.ledger_codes().count("embedder-offline") == 1, "a transition is recorded once"


@pytest.mark.skipif(
    not __import__("embodiment.continuity", fromlist=["x"]).eidetic_available(),
    reason="eidetic is not installed",
)
class TestTheDrainAgainstARealStore:
    """c44 / h5: CLI enqueues interleaved with daemon remember calls lose nothing."""

    @pytest.fixture(autouse=True)
    def _home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))

    def _batch_file(self, tmp_path: Path, n: int, start: int) -> Path:
        path = tmp_path / f"batch-{start}.ndjson"
        lines = [
            json.dumps(
                {
                    "id": f"pocket:synrec{i}:fact:{i}",
                    "type": "fact",
                    "text": f"synthetic interleaved fact number {i} about herons",
                    "metadata": {
                        "source": "pocket",
                        "recording_id": f"synrec{i}",
                        "title": "synthetic title",
                        "date": "2026-08-30",
                    },
                }
            )
            for i in range(start, start + n)
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_interleaved_ingest_and_remember_writes_lose_no_record(
        self, harness: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from embodiment import cli
        from embodiment import memory as mem
        from embodiment.daemon.drain import Drain
        from embodiment.ingest.spool import Spool

        state_dir = tmp_path / "daemon-state"
        state = DaemonState(state_dir)
        room = RoomMemory(
            tmp_path / "store", scope="gwen", added_by="gwen", ingest_scope=mem.INGEST_SCOPE
        )
        drain = Drain(Spool.for_state_dir(state_dir), room)
        h = harness(
            state=state,
            memory=room,
            lanes=app_module.AppLanes(recall_spawn=_sync_spawn, drain=drain),
        )
        h.app.start()

        per_batch, batches = 5, 10
        for b in range(batches):
            path = self._batch_file(tmp_path, per_batch, b * per_batch)
            assert (
                cli.main(
                    [
                        "memory",
                        "ingest",
                        "--file",
                        str(path),
                        "--state-dir",
                        str(state_dir),
                        "--apply",
                        "--json",
                    ]
                )
                == 0
            )
            for k in range(per_batch):
                n = b * per_batch + k
                assert h.app._remember_tool(fact=f"synthetic remembered note {n}").startswith("ok")
            h.app.pump()
        capsys.readouterr()

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            h.app.pump()
            if h.app.status()["ingest"]["inbox"]["pending"] == 0:
                break
            time.sleep(0.05)
        assert h.app.status()["ingest"]["inbox"]["pending"] == 0
        h.app.close(deadline=3.0)

        ingested = mem._enumerate_scope(
            data_dir=room.data_dir, scope=mem.INGEST_SCOPE, visibility="private", backend="files"
        )
        remembered = mem._enumerate_scope(
            data_dir=room.data_dir, scope="gwen", visibility="private", backend="files"
        )
        notes = [r for r in remembered if "synthetic remembered note" in str(r.get("text"))]
        assert len(ingested) == per_batch * batches
        assert len(notes) == per_batch * batches
