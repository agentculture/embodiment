"""The declared sample rate."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig
from embodiment.realtime import wire
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import FakeEndpoint

harness = _support.harness


class TestDeclaredSampleRate:
    """Decision 15 (#85): the session declares the EAR's rate, never an assumption."""

    def test_a_16k_ear_dials_a_16k_session(self, harness: Any) -> None:
        h = harness(endpoints=lambda: FakeEndpoint(name="host", sample_rate=16000))
        h.app.start()
        assert h.declared_rates == [16000]
        status = h.app.status()
        assert status["ear"]["sample_rate"] == 16000
        assert status["ear"]["declared_sample_rate"] == 16000

    def test_a_24k_ear_dials_a_24k_session(self, harness: Any) -> None:
        h = harness(endpoints=lambda: FakeEndpoint(name="browser", sample_rate=24000))
        h.app.start()
        assert h.declared_rates == [24000]
        assert h.app.status()["ear"]["declared_sample_rate"] == 24000

    def test_a_handover_between_rates_re_dials(self, harness: Any) -> None:
        """The rate is in the session's URL, so it cannot change under a live one."""
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        h.app.attach_ear("host", FakeEndpoint(name="host", sample_rate=16000))
        assert h.declared_rates == [16000]
        h.clear()

        h.app.attach_ear("browser", FakeEndpoint(name="browser", sample_rate=24000))

        assert h.declared_rates == [16000, 24000], "the session kept the old rate"
        assert app_module.APP_EARS_REDIALLED in h.ledger_codes()
        status = h.app.status()
        assert status["ear"]["declared_sample_rate"] == 24000
        assert status["ear"]["sessions"] == 2
        assert status["ear"]["redials"] == 1
        dialling = [e for e in h.events("state") if e.data.get("status") == "dialling"]
        assert dialling
        assert dialling[-1].data["input_sample_rate"] == 24000

    def test_a_handover_at_the_same_rate_keeps_the_session(self, harness: Any) -> None:
        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        h.app.attach_ear("a", FakeEndpoint(name="a", sample_rate=16000))
        h.app.attach_ear("b", FakeEndpoint(name="b", sample_rate=16000))
        assert h.declared_rates == [16000], "a same-rate handover re-dialled"
        assert h.app.status()["ear"]["sessions"] == 1
        assert app_module.APP_EARS_REDIALLED not in h.ledger_codes()

    def test_the_real_host_endpoint_declares_its_native_rate(self, harness: Any) -> None:
        """Against the real class, not a fake: 16 kHz native after t7 round 6."""
        from embodiment.audio.host import CAPTURE_RATE_HZ, HostEndpoint

        h = harness(endpoints=lambda: HostEndpoint(which=lambda name: None))
        h.app.start()
        assert CAPTURE_RATE_HZ == 16000
        assert h.declared_rates == [16000]

    def test_the_null_endpoint_declares_its_own_rate(self, harness: Any) -> None:
        from embodiment.audio.endpoint import SAMPLE_RATE_HZ

        h = harness(endpoints=lambda: None)
        h.app.start()
        assert h.app.status()["ear"]["active"] == "null"
        assert h.declared_rates == [SAMPLE_RATE_HZ]

    def test_the_browser_ear_declares_24k_by_contract_not_by_fallback(self, harness: Any) -> None:
        """t14 round 3 gave :class:`RemoteEndpoint` the protocol's ``sample_rate``.

        The distinction this pins is the one that mattered while it was
        missing: before, a browser ear produced 24000 because the *fallback*
        happens to be the wire default, with ``app-ear-rate-unknown`` in the
        ledger saying so. Now it comes from the endpoint itself, and the
        absence of that record is the evidence.
        """
        from embodiment.audio.remote import RemoteEndpoint

        endpoint = RemoteEndpoint(secret="s" * 32, port=0)
        assert app_module._endpoint_rate_or_none(endpoint) == 24000

        h = harness()
        h.app.attach_ear("browser", endpoint)
        try:
            assert h.declared_rates == [24000]
            assert app_module.APP_EAR_RATE_UNKNOWN not in h.ledger_codes()
            status = h.app.status()
            assert status["ear"]["sample_rate"] == 24000
            assert status["ear"]["declared_sample_rate"] == 24000
        finally:
            h.app.detach_ear()

    def test_a_host_to_browser_handover_re_dials_from_16k_to_24k(self, harness: Any) -> None:
        """The two real endpoints, at their two real rates, in one handover."""
        from embodiment.audio.host import CAPTURE_RATE_HZ, HostEndpoint
        from embodiment.audio.remote import RemoteEndpoint

        h = harness(config=AppConfig(preempt_ear=True, poll_interval_s=0.01))
        h.app.attach_ear("host", HostEndpoint(which=lambda name: None))
        assert h.declared_rates == [CAPTURE_RATE_HZ]

        browser = RemoteEndpoint(secret="s" * 32, port=0)
        h.app.attach_ear("browser", browser)
        try:
            assert h.declared_rates == [CAPTURE_RATE_HZ, 24000]
            assert app_module.APP_EARS_REDIALLED in h.ledger_codes()
            assert app_module.APP_EAR_RATE_UNKNOWN not in h.ledger_codes()
        finally:
            h.app.detach_ear()

    def test_status_carries_both_target_verifications(self, harness: Any) -> None:
        """t7 round 7: the dashboard and t21 assert these BEFORE the first turn.

        A playback stream on the wrong sink is Gwen talking to the monitor; a
        capture stream on the wrong source is Gwen listening to it. Both are
        the endpoint's own verdict, surfaced in a block this module owns.
        """

        class Verifying(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {
                    **super().status(),
                    "playback_target_verified": True,
                    "capture_target_verified": True,
                }

        h = harness()
        h.app.attach_ear("host", Verifying())
        ear = h.app.status()["ear"]
        assert ear["playback_target_verified"] is True
        assert ear["capture_target_verified"] is True

    def test_a_mis_linked_stream_reads_false_not_missing(self, harness: Any) -> None:
        class MisLinked(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {
                    **super().status(),
                    "playback_target_verified": False,
                    "capture_target_verified": True,
                }

        h = harness()
        h.app.attach_ear("host", MisLinked())
        ear = h.app.status()["ear"]
        assert ear["playback_target_verified"] is False
        assert ear["capture_target_verified"] is True

    def test_a_checked_target_reads_true_and_an_unchecked_one_false(self, harness: Any) -> None:
        """``*_target`` answers "was it checked", never the node name."""

        class Verifying(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {
                    **super().status(),
                    "playback_target_verified": True,
                    "capture_target_verified": False,
                }

        h = harness()
        h.app.attach_ear("host", Verifying())
        ear = h.app.status()["ear"]
        assert ear["playback_target"] is True
        assert ear["capture_target"] is True
        assert ear["playback_target_verified"] is True
        assert ear["capture_target_verified"] is False

        h.app.detach_ear()
        h.app.attach_ear("browser", FakeEndpoint())
        ear = h.app.status()["ear"]
        assert ear["playback_target"] is False
        assert ear["capture_target"] is False

    def test_no_node_name_ever_reaches_the_status_block(self, harness: Any) -> None:
        """A target is a boolean here; the name stays inside the endpoint."""

        class Named(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {
                    "playback_target_verified": True,
                    "capture_target_verified": True,
                    "pw_sink_node_name": "alsa_output.usb-Seeed_MARKERNODE",
                }

        h = harness()
        h.app.attach_ear("host", Named())
        ear = dict(h.app.status()["ear"])
        ear.pop("endpoint", None)  # the endpoint's own blob is its own business
        assert "MARKERNODE" not in json.dumps(ear, ensure_ascii=False)
        assert ear["playback_target"] is True

    def test_status_carries_the_playback_conditions(self, harness: Any) -> None:
        """t7 round 8: a reply nobody can hear is a fact about the sink."""

        class Quiet(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {
                    **super().status(),
                    "playback_volume": 0.35,
                    "playback_muted_by_system": False,
                    "playback_latency_ms": 40,
                }

        h = harness()
        h.app.attach_ear("host", Quiet())
        ear = h.app.status()["ear"]
        assert ear["playback_volume"] == 0.35
        assert ear["playback_muted_by_system"] is False
        assert ear["playback_latency_ms"] == 40

    def test_an_endpoint_that_cannot_say_reports_none_not_fine(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("browser", FakeEndpoint())
        ear = h.app.status()["ear"]
        assert ear["playback_volume"] is None
        assert ear["playback_muted_by_system"] is None
        assert ear["playback_latency_ms"] is None

    def test_a_quiet_sink_is_folded_into_the_degradations(self, harness: Any) -> None:
        """Round 8 reports it as a counter, not on a degradation slot."""

        class QuietSink(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {**super().status(), "playback_quiet_count": 2}

        h = harness()
        h.clear()
        h.app.attach_ear("host", QuietSink())

        assert app_module.ENDPOINT_PLAYBACK_QUIET in h.ledger_codes()
        published = [e.data["code"] for e in h.events("degradation")]
        assert app_module.ENDPOINT_PLAYBACK_QUIET in published
        assert h.app.status()["degradations"][app_module.ENDPOINT_PLAYBACK_QUIET] == 1

    def test_a_sink_at_full_volume_folds_nothing(self, harness: Any) -> None:
        class Loud(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {**super().status(), "playback_quiet_count": 0}

        h = harness()
        h.app.attach_ear("host", Loud())
        assert app_module.ENDPOINT_PLAYBACK_QUIET not in h.ledger_codes()

    def test_the_quiet_code_matches_the_endpoints_own(self) -> None:
        """The literal is written out here because the import graph forbids the
        import; this is the test that stops the two drifting apart."""
        from embodiment.audio.host import DEGRADED_PLAYBACK_QUIET

        assert app_module.ENDPOINT_PLAYBACK_QUIET == DEGRADED_PLAYBACK_QUIET

    def test_status_carries_the_ambiguous_counts(self, harness: Any) -> None:
        """t7 round 10: a name match refused because the dump had not settled."""

        class Ambiguous(FakeEndpoint):
            def status(self) -> dict[str, object]:
                return {
                    **super().status(),
                    "playback_target_verified": True,
                    "capture_target_verified": True,
                    "playback_target_ambiguous_count": 2,
                    "capture_target_ambiguous_count": 0,
                }

        h = harness()
        h.app.attach_ear("host", Ambiguous())
        ear = h.app.status()["ear"]
        assert ear["playback_target_ambiguous_count"] == 2
        assert ear["capture_target_ambiguous_count"] == 0
        # A count beside a True verdict still matters: the answer took more
        # than one look, and that is worth seeing rather than smoothing over.
        assert ear["playback_target_verified"] is True

    def test_an_endpoint_that_cannot_count_ambiguity_reads_none(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("browser", FakeEndpoint())
        ear = h.app.status()["ear"]
        assert ear["playback_target_ambiguous_count"] is None
        assert ear["capture_target_ambiguous_count"] is None

    def test_an_endpoint_that_does_not_verify_reads_none_not_false(self, harness: Any) -> None:
        """``None`` is "not applicable", which is not the same claim as "wrong"."""
        h = harness()
        h.app.attach_ear("browser", FakeEndpoint())
        ear = h.app.status()["ear"]
        assert ear["playback_target_verified"] is None
        assert ear["capture_target_verified"] is None

    def test_an_endpoint_that_cannot_say_is_recorded_not_assumed(self, harness: Any) -> None:
        class Mute(FakeEndpoint):
            @property
            def sample_rate(self) -> int:  # type: ignore[override]
                raise RuntimeError("no idea")

        h = harness()
        h.app.attach_ear("odd", Mute())
        assert app_module.APP_EAR_RATE_UNKNOWN in h.ledger_codes()
        assert h.declared_rates == [wire.INPUT_SAMPLE_RATE]

    def test_a_nonsense_rate_is_recorded_not_declared(self, harness: Any) -> None:
        h = harness()
        h.app.attach_ear("odd", FakeEndpoint(sample_rate=0))
        assert app_module.APP_EAR_RATE_UNKNOWN in h.ledger_codes()
        assert h.declared_rates == [wire.INPUT_SAMPLE_RATE]

    def test_app_py_never_writes_a_sample_rate_down(self) -> None:
        """Structural: every rate comes from the ear, so none is a literal here.

        Narrow on purpose — a blunt search for ``16000`` also finds
        ``max_tokens=16000``, which has nothing to do with audio. This checks
        the lines that actually talk about a rate.
        """
        # The package's facade and every module of the package.
        source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(Path(app_module.__file__).parent.rglob("*.py"))
        )
        offenders = [
            line.strip()
            for line in source.splitlines()
            if not line.lstrip().startswith("#")
            and ("sample_rate" in line or "input_sample_rate" in line)
            and re.search(r"\b\d{4,6}\b", line)
        ]
        assert not offenders, offenders

    def test_the_guard_would_catch_a_written_down_rate(self) -> None:
        """A test of the test: the pattern above really does reject a literal."""
        planted = "    config = RealtimeConfig(input_sample_rate=24000)"
        assert re.search(r"\b\d{4,6}\b", planted)
        assert "sample_rate" in planted
