"""The daemon application: wiring, one ear, zero clients (plan task ``t15``).

Every seam is injected and faked. This file keeps the opt-in, zero-clients and one-ear
tests, and re-exports the shared fakes and helpers other test files import from here
(they live in ``tests/_daemon_app_support*.py``)."""

from __future__ import annotations

import json

# Other test files import these names from here; they now live in the support modules.
from types import SimpleNamespace  # noqa: F401
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from tests import _daemon_app_support as _support
from tests._daemon_app_support import (  # noqa: F401
    _MEASURED_24_MAX_MS,
    _MEASURED_OUTLIER,
    _MEASURED_SENSES_MEDIAN_S,
    _MEASURED_VOLUME,
    Harness,
    _bounded_teardown,
    _RecordingServer,
    _settle,
    _status_without_clients,
    _swallow,
    _sync_spawn,
    _t16_harness,
    config_bind,
    make_complete,
    silent_pcm,
)
from tests._daemon_app_support_fakes import (  # noqa: F401
    FROZEN_NOW,
    REPLY,
    SPEECH,
    BlockingDrain,
    FakeEars,
    FakeEndpoint,
    FakeTts,
    HeldSpawn,
    ScriptedComplete,
    _FakePopen,
    _LiveStdout,
)
from tests._daemon_app_support_text import (  # noqa: F401
    NEWS_TEXT,
    POCKET_TEXT,
    FakeCountingMemory,
    FakeSemanticMemory,
    _news_record,
    _pocket_record,
)

harness = _support.harness


# ── criterion 1: zero clients ─────────────────────────────────────────────────


class TestLiveIsOptIn:
    """d6 (operator, 2026-10-24): live voice is off until the Live button opts in."""

    def test_the_default_daemon_starts_with_no_ear_and_says_so(self, harness: Any) -> None:
        h = harness(listen_on_start=False)
        h.app.start()
        assert h.app.status()["ear"]["active"] is None
        mic = h.events("mic")
        assert mic, "the page must be told the mic is off, not left guessing"
        assert mic[-1].data == {"hot": False, "ear": None}

    def test_the_shipped_config_default_is_off(self) -> None:
        assert AppConfig().listen_on_start is False

    def test_live_on_off_and_on_again(self, harness: Any) -> None:
        h = harness(listen_on_start=False)
        h.app.start()
        controls = h.app.controls()
        controls.start_voice()
        assert h.app.status()["ear"]["active"] == "host"
        assert h.events("mic")[-1].data["hot"] is True
        controls.stop_voice()
        assert h.app.status()["ear"]["active"] is None
        assert h.events("mic")[-1].data["hot"] is False
        controls.start_voice()
        assert h.app.status()["ear"]["active"] == "host"

    def test_listen_on_start_keeps_the_old_hot_mic(self, harness: Any) -> None:
        h = harness(listen_on_start=True)
        h.app.start()
        assert h.app.status()["ear"]["active"] == "host"

    def test_the_env_flag_opts_in(self, monkeypatch: pytest.MonkeyPatch) -> None:
        realtime = SimpleNamespace(gateway_url="http://g.invalid", api_key="")
        monkeypatch.delenv(app_module.ENV_LISTEN_ON_START, raising=False)
        off = app_module._config_from_env(realtime, "semantic", None)
        monkeypatch.setenv(app_module.ENV_LISTEN_ON_START, "1")
        on = app_module._config_from_env(realtime, "semantic", None)
        assert (off.listen_on_start, on.listen_on_start) == (False, True)

    def test_the_start_verb_hands_listen_to_the_child(self) -> None:
        from embodiment.cli import _build_parser
        from embodiment.cli._commands import start as start_cmd

        listen = start_cmd._http_env(_build_parser().parse_args(["start", "--listen"]))
        plain = start_cmd._http_env(_build_parser().parse_args(["start"]))
        assert listen[app_module.ENV_LISTEN_ON_START] == "1"
        assert plain[app_module.ENV_LISTEN_ON_START] == "0"


class TestZeroClients:
    """With nobody watching, a full turn still happens; a watcher changes nothing."""

    def test_a_full_turn_completes_with_zero_clients(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        assert h.app.status()["clients"]["count"] == 0

        result = h.app.run_turn(SPEECH)

        assert result.spoken == REPLY
        assert h.app.status()["clients"]["count"] == 0
        assert [e.data["text"] for e in h.events("transcript")] == [SPEECH]
        assert [e.data["text"] for e in h.events("reply")] == [REPLY]
        assert h.app.status()["turns"]["completed"] == 1

    def test_attaching_then_detaching_a_client_changes_no_daemon_state(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        h.app.run_turn(SPEECH)
        _settle(h.app)
        before = _status_without_clients(h.app)

        h.app.attach_client()
        h.app.attach_client(remote=True)
        h.app.detach_client()
        h.app.detach_client(remote=True)

        assert _status_without_clients(h.app) == before

    def test_the_client_count_is_published_as_information(self, harness: Any) -> None:
        h = harness()
        h.app.attach_client()
        h.app.attach_client(remote=True)
        h.app.detach_client()

        counts = [event.data["count"] for event in h.events("clients")]
        assert counts == [1, 2, 1]
        assert [event.data["remote"] for event in h.events("clients")] == [0, 1, 1]

    def test_the_turn_runs_identically_with_and_without_clients(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("host", FakeEndpoint())
        first = h.app.run_turn(SPEECH)
        h.app.attach_client()
        h.app.attach_client()
        second = h.app.run_turn(SPEECH)
        assert first.spoken == second.spoken
        assert h.app.status()["turns"]["completed"] == 2

    def test_a_client_count_of_zero_never_blocks_speech(self, harness: Any) -> None:
        endpoint = FakeEndpoint()
        h = harness(endpoints=lambda: endpoint)
        h.app.attach_ear("host", endpoint)
        h.app.run_turn(SPEECH)
        assert endpoint.played, "nothing was queued to the speaker"


# ── criterion 2: one ear ──────────────────────────────────────────────────────


class TestOneEar:
    """Exactly one attached endpoint, and the handover is said out loud."""

    def test_a_second_ear_pre_empts_with_exactly_one_handover_event(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        second = FakeEndpoint(name="browser")
        h.app.attach_ear("host", first)
        h.clear()  # forget the first attach
        handover = h.app.attach_ear("browser", second)

        assert handover.attached
        assert handover.preempted
        assert not handover.refused
        assert handover.previous == "host"
        states = [e for e in h.events("state") if e.data.get("component") == "ear"]
        assert len(states) == 1, states
        assert states[0].data["status"] == "handover"
        assert states[0].data["ear"] == "browser"
        assert states[0].data["previous"] == "host"
        assert app_module.APP_EAR_PREEMPTED in h.ledger_codes()

    def test_a_second_ear_is_refused_visibly(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=False, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        second = FakeEndpoint(name="browser")
        h.app.attach_ear("host", first)
        h.clear()
        handover = h.app.attach_ear("browser", second)

        assert not handover.attached
        assert handover.refused
        assert handover.ear == "browser"
        assert handover.previous == "host"
        states = [e for e in h.events("state") if e.data.get("component") == "ear"]
        assert len(states) == 1
        assert states[0].data["status"] == "refused"
        assert app_module.APP_EAR_REFUSED in h.ledger_codes()
        assert h.app.status()["ear"]["active"] == "host"
        assert second.attached is False

    def test_a_pre_empted_ear_stops_capturing_before_the_new_one_starts(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        second = FakeEndpoint(name="browser")
        h.app.attach_ear("host", first)
        h.app.attach_ear("browser", second)
        assert first.capturing is False
        assert first.attached is False
        assert second.capturing is True
        assert h.app.status()["ear"]["active"] == "browser"

    def test_never_two_capture_callbacks_feed_the_ears(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        second = FakeEndpoint(name="browser")
        h.app.attach_ear("host", first)
        h.app.attach_ear("browser", second)

        first.on_frame(silent_pcm())  # the displaced ear's capture thread, one frame late
        second.on_frame(silent_pcm())

        assert len(h.ears.sent) == 1, "a displaced ear still reached the gateway"
        assert h.app.status()["audio"]["frames_from_stale_ear"] == 1
        # One late frame is what a handover looks like, not a fault.
        assert app_module.APP_FRAME_FROM_STALE_EAR not in h.ledger_codes()

    def test_one_late_frame_is_published_but_not_recorded(self, harness: Any) -> None:
        """Seen on the first live stop: the handover swap put one in the ledger."""
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        h.app.attach_ear("host", first)
        h.app.attach_ear("browser", FakeEndpoint(name="browser"))
        h.clear()

        first.on_frame(silent_pcm())

        assert app_module.APP_FRAME_FROM_STALE_EAR not in h.ledger_codes()
        assert h.events("degradation") == []
        stale = [e for e in h.events("state") if e.data.get("status") == "stale-frame"]
        assert len(stale) == 1
        assert stale[0].data["stale_frames"] == 1
        assert h.app.status()["audio"]["frames_from_stale_ear"] == 1

    def test_an_ear_that_will_not_stop_is_recorded(self, harness: Any) -> None:
        """A count that keeps growing past the tolerance IS the fault."""
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        h.app.attach_ear("host", first)
        h.app.attach_ear("browser", FakeEndpoint(name="browser"))
        h.clear()

        frame = silent_pcm()
        for _ in range(app_module._STALE_FRAME_TOLERANCE):
            first.on_frame(frame)
        assert app_module.APP_FRAME_FROM_STALE_EAR not in h.ledger_codes()

        for _ in range(40):  # it still will not stop
            first.on_frame(frame)

        records = [c for c in h.ledger_codes() if c == app_module.APP_FRAME_FROM_STALE_EAR]
        assert len(records) == 1, "one record per runaway ear, not one per frame"
        stale = [e for e in h.events("state") if e.data.get("status") == "stale-frame"]
        assert len(stale) == 2, "published on the first frame and on the crossing only"

    def test_a_new_handover_starts_the_stale_count_again(self, harness: Any) -> None:
        """The per-generation count is kept for one generation, so nothing accrues."""
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        first = FakeEndpoint(name="a")
        h.app.attach_ear("a", first)
        second = FakeEndpoint(name="b")
        h.app.attach_ear("b", second)
        first.on_frame(silent_pcm())
        h.app.attach_ear("c", FakeEndpoint(name="c"))
        second.on_frame(silent_pcm())

        assert h.app.status()["audio"]["frames_from_stale_ear"] == 2
        assert app_module.APP_FRAME_FROM_STALE_EAR not in h.ledger_codes()

    def test_a_refused_ear_never_feeds_the_ears(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=False, poll_interval_s=0.01))
        first = FakeEndpoint(name="host")
        second = FakeEndpoint(name="browser")
        h.app.attach_ear("host", first)
        h.app.attach_ear("browser", second)
        assert second.on_frame is None
        first.on_frame(silent_pcm())
        assert len(h.ears.sent) == 1

    def test_re_attaching_the_same_name_is_still_one_handover(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()
        h.app.attach_ear("host", FakeEndpoint())
        states = [e for e in h.events("state") if e.data.get("component") == "ear"]
        assert len(states) == 1
        assert h.app.status()["ear"]["handovers"] == 1

    def test_detaching_publishes_one_state_event_and_leaves_no_ear(self, harness: Any) -> None:
        h = harness()
        endpoint = FakeEndpoint()
        h.app.attach_ear("host", endpoint)
        h.clear()
        outcome = h.app.detach_ear()
        assert outcome.attached is False
        assert outcome.previous == "host"
        states = [e for e in h.events("state") if e.data.get("component") == "ear"]
        assert len(states) == 1
        assert states[0].data["status"] == "detached"
        assert h.app.status()["ear"]["active"] is None
        assert endpoint.closed is True

    def test_the_ear_name_is_restricted_to_a_safe_charset(self, harness: Any) -> None:
        h = harness()
        handover = h.app.attach_ear("../../etc/passwd\x00\u202e", FakeEndpoint())
        assert "/" not in handover.ear
        assert "\x00" not in handover.ear
        assert "\u202e" not in handover.ear
        blob = json.dumps(h.app.status(), ensure_ascii=False)
        assert "/etc/passwd" not in blob

    def test_hot_mic_on_attach_is_published_and_mutable(self, harness: Any) -> None:
        h = harness()
        endpoint = FakeEndpoint()
        h.app.attach_ear("host", endpoint)
        mics = h.events("mic")
        assert mics
        assert mics[-1].data["hot"] is True
        h.app.set_mute(True)
        assert endpoint.muted is True
        assert h.events("mic")[-1].data["hot"] is False

    def test_an_endpoint_that_refuses_to_capture_is_recorded_not_attached(
        self, harness: Any
    ) -> None:
        h = harness()
        handover = h.app.attach_ear("host", FakeEndpoint(fail_on="start_capture"))
        assert handover.attached is False
        assert app_module.APP_EAR_ATTACH_FAILED in h.ledger_codes()
        assert h.app.status()["ear"]["active"] is None
