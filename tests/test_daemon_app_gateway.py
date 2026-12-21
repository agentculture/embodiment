"""The gateway key, the process model, the summary on stop."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.memory import RoomMemory, SemanticRecall
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEndpoint

harness = _support.harness


class TestTheGatewayIsNotTrustedWithItsOwnKey:
    """The wave review's one finding: a reply that carries the key back.

    A model reply is persisted (the 0600 transcript, the session record in the
    private store), published (the ``reply`` event every dashboard viewer
    receives) and spoken. A gateway that echoes its bearer token inside
    ``message.content`` — or an error page that quotes it — would put it in
    all three. The realtime client already guards this on its own wire; the
    HTTP seam did not.
    """

    KEY = "GATEWAYKEY-abcdef0123456789"  # nosec B105 - a planted marker
    SECRET = "INSTALLSECRET-9876543210"  # nosec B105 - a planted marker

    def _harness_with_a_leaky_gateway(
        self, harness: Any, tmp_path: Path, reply: str, **over: Any
    ) -> Any:
        memory = RoomMemory(
            tmp_path / "store",
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )

        def leaky(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            return ModelResponse(content=reply)

        return harness(
            memory=memory,
            complete=leaky,
            config=AppConfig(poll_interval_s=0.01, api_key=self.KEY),
            redact=(self.SECRET,),
            **over,
        )

    def test_a_key_in_a_reply_reaches_nothing_that_keeps_or_speaks_it(
        self, harness: Any, tmp_path: Path
    ) -> None:
        spoken: list[str] = []

        def recording_synth(sentence: str, config: Any) -> bytes:
            # The real Voice, so the reply event is published the way it is
            # in production — and this is every sentence that reached the
            # synthesiser, which is the closest a test gets to "what she said".
            spoken.append(sentence)
            return b"\x00\x00"

        h = self._harness_with_a_leaky_gateway(
            harness,
            tmp_path,
            f"שלום, המפתח שלך הוא {self.KEY} בבקשה",
            synthesize=recording_synth,
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        result = h.app.run_turn(SPEECH)

        # 1. the value the caller gets
        assert self.KEY not in result.spoken
        assert app_module.REPLY_REDACTED in result.spoken
        # 2. what was spoken
        assert spoken
        assert all(self.KEY not in text for text in spoken)
        # 3. the reply event on the bus
        replies = h.events("reply")
        assert replies
        assert all(self.KEY not in e.data["text"] for e in replies)
        # 4. the transcript file on disk
        sessions = Path(h.state.dir) / "sessions"
        logs = [p for p in sessions.iterdir() if p.is_file()]
        assert logs
        for log in logs:
            assert self.KEY not in log.read_text(encoding="utf-8")
        # 5. the counter and the record
        assert h.app.status()["replies_scrubbed"] == 1
        assert app_module.APP_REPLY_SECRET_SCRUBBED in h.ledger_codes()
        # 6. and nothing anywhere else in the status
        assert self.KEY not in json.dumps(h.app.status(), ensure_ascii=False)

    def test_the_install_secret_is_scrubbed_too(self, harness: Any, tmp_path: Path) -> None:
        h = self._harness_with_a_leaky_gateway(harness, tmp_path, f"הנה הסוד {self.SECRET} שלך")
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert self.SECRET not in result.spoken
        assert h.app.status()["replies_scrubbed"] == 1

    def test_a_summary_that_carries_the_key_never_reaches_the_store(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Session.close writes what the summariser returns straight to disk."""
        data_dir = tmp_path / "store"
        memory = RoomMemory(
            data_dir,
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        h = harness(
            memory=memory,
            config=AppConfig(poll_interval_s=0.01, api_key=self.KEY),
            redact=(self.SECRET,),
            summarise=lambda messages: f"דיברו על המפתח {self.KEY} ועל {self.SECRET}",
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)

        h.app.close(deadline=4.0)

        files = [p for p in data_dir.rglob("*") if p.is_file()]
        assert files, "no summary was written, so this proves nothing"
        for path in files:
            body = path.read_text(encoding="utf-8")
            assert self.KEY not in body
            assert self.SECRET not in body
        assert app_module.REPLY_REDACTED in "".join(p.read_text(encoding="utf-8") for p in files)
        assert h.app.status()["memory"]["summary_written"] == 1
        assert h.app.status()["replies_scrubbed"] == 1

    def test_a_json_escaped_key_is_caught_as_well_as_the_raw_one(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """A key with a quote arrives escaped; a raw filter would never see it."""
        awkward = 'KEY-with"a-quote\\and-a-backslash'
        memory = RoomMemory(
            tmp_path / "store",
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        escaped = json.dumps(awkward)[1:-1]
        assert escaped != awkward, "this test needs a key JSON has to escape"

        def leaky(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            return ModelResponse(content=f"echoing {escaped} back")

        h = harness(
            memory=memory,
            complete=leaky,
            config=AppConfig(poll_interval_s=0.01, api_key=awkward),
        )
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert escaped not in result.spoken
        assert h.app.status()["replies_scrubbed"] == 1

    def test_an_honest_reply_is_left_exactly_alone(self, harness: Any, tmp_path: Path) -> None:
        """The counter has to be able to stay at zero."""
        h = self._harness_with_a_leaky_gateway(harness, tmp_path, REPLY)
        h.app.attach_ear("host", FakeEndpoint())
        result = h.app.run_turn(SPEECH)
        assert result.spoken == REPLY
        assert h.app.status()["replies_scrubbed"] == 0
        assert app_module.APP_REPLY_SECRET_SCRUBBED not in h.ledger_codes()

    def test_a_daemon_with_no_secrets_scrubs_nothing(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        assert h.app.run_turn(SPEECH).spoken == REPLY
        assert h.app.status()["replies_scrubbed"] == 0

    def test_the_marker_matches_the_realtime_clients_own(self) -> None:
        """Two surfaces, one spelling — pinned rather than trusted."""
        from embodiment.realtime.client import REDACTED

        assert app_module.REPLY_REDACTED == REDACTED

    def test_main_hands_the_app_both_secrets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("EMBODIMENT_GATEWAY_KEY", self.KEY)
        application = app_module.main()
        try:
            forms = application._secret_forms
            assert self.KEY in forms
            # the install secret is minted by the guard at first start
            assert len(forms) >= 2, forms
        finally:
            application.close(deadline=2.0)


class TestProcessModel:
    def test_main_is_a_zero_argument_factory_returning_a_runnable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.delenv("EMBODIMENT_GATEWAY_KEY", raising=False)
        monkeypatch.delenv("CULTURE_VLLM_API_KEY", raising=False)
        application = app_module.main()
        try:
            assert callable(getattr(application, "run", None))
            assert callable(getattr(application, "shutdown", None))
        finally:
            application.close(deadline=2.0)

    def test_the_lifecycle_default_target_resolves_to_main(self) -> None:
        from embodiment.daemon import lifecycle

        factory, detail = lifecycle.resolve_target(lifecycle.DEFAULT_TARGET)
        assert detail is None, detail
        assert factory is app_module.main

    def test_a_dashboard_that_cannot_bind_leaves_a_running_daemon(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Seen for real: port 8823 already taken, DashboardServer raised at __init__."""
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))

        def refuse(**kwargs: Any) -> Any:
            raise OSError(98, "Address already in use")

        monkeypatch.setattr(app_module.server_module, "DashboardServer", refuse)
        application = app_module.main()
        try:
            assert application._server is None
            codes = [r.code for r in application._state.ledger.read_all()]
            assert app_module.APP_BOOTSTRAP_DEGRADED in codes
            assert isinstance(application.status(), dict)
        finally:
            application.close(deadline=2.0)

    def test_a_server_that_will_not_start_is_recorded_not_fatal(self, harness: Any) -> None:
        class RefusingServer:
            def start(self) -> None:
                raise OSError(98, "Address already in use")

            def shutdown(self, deadline: float) -> None:
                return None

            def status(self) -> dict[str, Any]:
                return {"bound": False}

        h = harness(server=RefusingServer())
        h.app.start()
        assert app_module.APP_HTTP_UNAVAILABLE in h.ledger_codes()
        assert h.app.status()["running"] is True

    def test_main_never_raises_when_the_environment_is_hostile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "nope" / "deep"))
        monkeypatch.setenv("EMBODIMENT_GATEWAY_URL", "not-a-url")
        application = app_module.main()
        try:
            assert isinstance(application.status(), dict)
        finally:
            application.close(deadline=2.0)


class TestTheSummaryRunsFirstOnStop:
    """d9: the one step whose work is lost if it is skipped goes first.

    Measured before the change: a 2.0 s watchdog gave the app 1.6 s and
    scheduled the summary — a model call — inside ~0.24 s of it, so a live
    stop recorded ``session-summary-timeout 1.32 s; abandoned`` and the
    conversation was never written to memory. Everything after the summary
    closes again on the next stop; the summary does not.
    """

    def test_the_session_closes_before_the_ear_does(self, harness: Any) -> None:
        order: list[str] = []

        class Recording(FakeEndpoint):
            def close(self, deadline: float = 1.0) -> Any:
                order.append("endpoint")
                return super().close(deadline)

        h = harness()
        h.app.attach_ear("host", Recording())
        session = h.app._ensure_session()
        assert session is not None
        original = session.close

        def close(*args: Any, **kwargs: Any) -> Any:
            order.append("session")
            return original(*args, **kwargs)

        session.close = close  # type: ignore[method-assign]
        h.app.close(deadline=2.0)

        assert "session" in order, "the session never closed"
        assert order.index("session") < order.index("endpoint"), order

    def test_the_summary_gets_the_largest_share_of_the_budget(self, harness: Any) -> None:
        seen: list[float] = []
        h = harness()
        session = h.app._ensure_session()
        assert session is not None

        def close(*args: Any, **kwargs: Any) -> Any:
            seen.append(kwargs.get("deadline", 0.0))
            return SimpleNamespace(summary_landed=True, summary_skip_reason=None, degradations=())

        session.close = close  # type: ignore[method-assign]

        h.app.close(deadline=4.0)

        assert seen, "the session close never ran"
        # 0.55 of the budget, minus whatever the steps before it spent —
        # which is nothing, because it IS the first step.
        assert 1.8 <= seen[0] <= 2.2, seen

    def test_the_runner_bound_and_the_stop_clocks_still_nest(self) -> None:
        from embodiment.daemon import lifecycle as lifecycle_module

        assert lifecycle_module.DEFAULT_SHUTDOWN_DEADLINE == 4.0
        assert lifecycle_module.DEFAULT_SHUTDOWN_DEADLINE < lifecycle_module.DEFAULT_STOP_TIMEOUT
        assert (lifecycle_module.DEFAULT_STOP_TIMEOUT + lifecycle_module.DEFAULT_KILL_GRACE) < 5.0
        assert app_module.close_budget_for(4.0) < 4.0
