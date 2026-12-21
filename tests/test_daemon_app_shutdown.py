"""Shutdown and the one shutdown clock."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.memory import RoomMemory, SemanticRecall
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEars, FakeEndpoint

harness = _support.harness


class TestShutdown:
    def test_close_is_idempotent_and_bounded(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        started = time.monotonic()
        first = h.app.close(deadline=2.0)
        second = h.app.close(deadline=2.0)
        assert time.monotonic() - started < 6.0
        assert first.closed is True
        assert second.already_closed is True

    def test_run_returns_zero_when_the_stop_event_is_set(self, harness: Any) -> None:
        h = harness()
        stop = threading.Event()
        returned: list[Any] = []

        def runner() -> None:
            returned.append(h.app.run(stop))

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        time.sleep(0.2)
        stop.set()
        thread.join(timeout=8.0)
        assert not thread.is_alive(), "run() did not return within its bound"
        assert returned == [0]

    def test_close_reports_what_it_left_unfinished(self, harness: Any) -> None:
        h = harness()
        h.app.start()
        report = h.app.close(deadline=2.0)
        assert isinstance(report.to_dict(), dict)
        assert report.ears_stopped is True

    def test_close_returns_within_its_deadline_when_a_seam_hangs(self, harness: Any) -> None:
        """Found by attacking: a seam that ignores its deadline unbounded close()."""

        class HangingMemory:
            store_permission_failures = 0
            store_symlinks_skipped = 0
            pending = 0
            abandoned_dropped = 0
            scope = "gwen"
            data_dir = "/dev/null"
            last_recall_mode = None

            def recall(self, *args: Any, **kwargs: Any) -> Any:
                time.sleep(30)

            def close(self, deadline: float = 1.0) -> Any:
                time.sleep(30)

        h = harness(memory=HangingMemory())
        h.app.start()
        started = time.monotonic()
        report = h.app.close(deadline=1.0)
        assert time.monotonic() - started < 5.0, "close() outran its deadline"
        assert report.memory_closed is False
        assert "memory" in report.unfinished
        assert app_module.APP_SHUTDOWN_INCOMPLETE in h.ledger_codes()

    def test_a_stuck_turn_is_visible_in_status(self, harness: Any) -> None:
        release = threading.Event()

        def blocking_complete(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            release.wait(timeout=10)
            return ModelResponse(content=REPLY)

        h = harness(complete=blocking_complete)
        h.app.attach_ear("host", FakeEndpoint())
        thread = threading.Thread(target=lambda: h.app.run_turn(SPEECH), daemon=True)
        thread.start()
        deadline = time.monotonic() + 15.0
        while h.app.status()["turns"]["in_flight"] == 0:
            assert time.monotonic() < deadline, "a turn in flight was never visible"
            time.sleep(0.02)
        release.set()
        thread.join(timeout=5)
        assert h.app.status()["turns"]["in_flight"] == 0

    def test_a_stop_during_the_handshake_still_closes_the_ear(self, harness: Any) -> None:
        """Found by a 2-in-25 flake: close() used to skip an ear not yet serving.

        ``start()`` then ``close()`` with the handshake still in flight left
        the ears thread parked in ``events()`` with nothing ever telling it
        to stop — the ears step burned its whole slice on a join that could
        not succeed, and a real client would have left its socket open.
        """
        ears = FakeEars(connect_delay=0.3)
        h = harness(ears=ears)
        h.app.start()
        report = h.app.close(deadline=2.0)
        assert ears.closed is True, "the ear was never told to stop"
        assert report.ears_stopped is True
        assert "ears" not in report.unfinished

    def test_start_then_close_immediately_is_clean_every_time(self, harness: Any) -> None:
        """The flake's own shape, run enough times to catch it if it returns."""
        for _ in range(20):
            h = harness()
            h.app.start()
            report = h.app.close(deadline=2.0)
            assert report.ears_stopped is True
            assert report.unfinished == (), report.unfinished

    def test_the_client_is_given_the_bound_this_module_waits_on(self, harness: Any) -> None:
        """Lesson 1: the clock comes from the quantity it bounds, not the other way.

        Live, the client was handed the whole 5 s shutdown deadline while the
        wait was half the ears step's slice, so the wait timed out first and
        recorded ``close: TimeoutError`` against an ear that was closing
        perfectly well.
        """
        ears = FakeEars()
        h = harness(ears=ears)
        h.app.start()
        h.app.close(deadline=2.0)

        assert ears.close_deadlines, "the ear was never asked to close"
        given = ears.close_deadlines[0]
        assert given is not None
        assert given < 2.0, f"the client outranks its own waiter: {given}"

    def test_a_slow_close_that_finishes_is_not_a_timeout(self, harness: Any) -> None:
        """A close inside the client's own bound must not be recorded as a failure."""
        ears = FakeEars(close_delay=0.35)
        h = harness(ears=ears)
        h.app.start()
        report = h.app.close(deadline=4.0)

        assert ears.closed is True
        assert report.ears_stopped is True
        assert app_module.APP_EARS_THREAD_FAILED not in h.ledger_codes()
        assert app_module.APP_EARS_CLOSE_INCOMPLETE not in h.ledger_codes()

    def test_a_client_that_reports_its_own_close_incomplete_is_recorded(self, harness: Any) -> None:
        """The CLIENT's report is what says the handshake failed, not our clock."""
        h = harness(ears=FakeEars(graceful=False))
        h.app.start()
        h.app.close(deadline=2.0)
        assert app_module.APP_EARS_CLOSE_INCOMPLETE in h.ledger_codes()

    def test_a_close_that_really_never_finishes_is_named(self, harness: Any) -> None:
        """The record still exists for the case it was invented for."""

        class NeverCloses(FakeEars):
            async def close(self, deadline: Optional[float] = None) -> Any:
                self.close_deadlines.append(deadline)
                await asyncio.sleep(30)
                return SimpleNamespace(graceful=True)

        h = harness(ears=NeverCloses())
        h.app.start()
        started = time.monotonic()
        report = h.app.close(deadline=1.0)
        assert time.monotonic() - started < 6.0
        assert report.ears_stopped is False
        assert "ears" in report.unfinished

    def test_a_turn_after_close_is_refused_and_recorded(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.app.close(deadline=2.0)
        result = h.app.run_turn(SPEECH)
        assert result.spoken == ""
        assert app_module.APP_CLOSED in h.ledger_codes()


# ── one shutdown clock (review finding 1) ─────────────────────────────────────


class TestOneShutdownClock:
    """The runner's watchdog and the app's close budget are ONE clock.

    CLAUDE.md lesson 1: a clock sized against the wrong quantity silently
    becomes the measurement. The runner hard-exits ``DEFAULT_SHUTDOWN_DEADLINE``
    after a stop; the app used to close under its own 5.0 s and schedule the
    summary and the memory close past that watchdog, so a stop mid-turn ended
    in ``lifecycle-hard-exit`` with the summary never written.
    """

    def test_the_apps_close_budget_is_derived_strictly_below_the_runners(self) -> None:
        from embodiment.daemon import lifecycle

        for runner in (lifecycle.DEFAULT_SHUTDOWN_DEADLINE, 2.0, 0.5, 10.0):
            budget = app_module.close_budget_for(runner)
            assert 0 < budget < runner, (runner, budget)
            # Every scheduled share is a fraction <= 1.0 of the budget, so the
            # LAST step (the bus, at 1.0) is the latest anything is scheduled.
            assert budget * 1.0 < runner

    def test_main_reads_the_runners_deadline_from_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.daemon import lifecycle

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv(lifecycle.ENV_SHUTDOWN_DEADLINE, "2.0")
        application = app_module.main()
        try:
            assert application._config.shutdown_deadline == app_module.close_budget_for(2.0)
            assert application._config.shutdown_deadline < 2.0
        finally:
            application.close(deadline=2.0)

    def test_main_without_the_variable_still_sits_below_the_runners_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.daemon import lifecycle

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.delenv(lifecycle.ENV_SHUTDOWN_DEADLINE, raising=False)
        application = app_module.main()
        try:
            assert application._config.shutdown_deadline < lifecycle.DEFAULT_SHUTDOWN_DEADLINE
        finally:
            application.close(deadline=2.0)

    def test_a_garbage_variable_degrades_to_the_default_never_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.daemon import lifecycle

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv(lifecycle.ENV_SHUTDOWN_DEADLINE, "soon")
        application = app_module.main()
        try:
            assert application._config.shutdown_deadline == app_module.close_budget_for(
                lifecycle.DEFAULT_SHUTDOWN_DEADLINE
            )
        finally:
            application.close(deadline=2.0)

    def test_a_stop_mid_session_writes_the_summary_and_never_hard_exits(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """The failure from today's ledger, under the real runner's watchdog.

        One seam (memory) ignores its deadline, as the live memory layer can.
        The app's budget must be sized so the summary lands and close returns
        BEFORE the watchdog, whatever a late step does.
        """
        from embodiment.daemon import lifecycle

        release = threading.Event()

        class SlowCloseMemory(RoomMemory):
            def close(self, deadline: float = 1.0) -> Any:
                release.wait(15.0)
                return super().close(deadline=deadline)

        summaries: list[Any] = []

        def summarise(messages: list[dict[str, Any]]) -> str:
            summaries.append(messages)
            return "דיברו על החלב."

        runner_deadline = 2.0
        memory = SlowCloseMemory(
            tmp_path / "store",
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(
            memory=memory,
            summarise=summarise,
            config=AppConfig(
                poll_interval_s=0.01,
                shutdown_deadline=app_module.close_budget_for(runner_deadline),
            ),
        )
        exits: list[int] = []
        runner = lifecycle.DaemonRunner(
            h.app, state=h.state, exit_process=exits.append, shutdown_deadline=runner_deadline
        )
        worker = threading.Thread(
            target=lambda: runner.run(install_signal_handlers=False), daemon=True
        )
        worker.start()
        try:
            deadline = time.monotonic() + 5.0
            while h.app._ear_endpoint is None and time.monotonic() < deadline:
                time.sleep(0.01)
            h.app.run_turn(SPEECH)

            runner.request_stop("test")
            deadline = time.monotonic() + runner_deadline + 3.0
            while not exits and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            release.set()
        worker.join(timeout=3.0)

        assert exits == [0]
        codes = h.ledger_codes()
        assert lifecycle.HARD_EXIT_CODE not in codes, codes
        assert summaries, "the summariser was never called"
        assert h.app.status()["memory"]["summary_written"] == 1
        report = h.app._close_report
        assert report is not None
        assert report.elapsed_s < runner_deadline
        assert "memory" in report.unfinished, "the seam that ignored its deadline must be named"
