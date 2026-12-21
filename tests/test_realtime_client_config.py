"""Part of the ``test_realtime_client`` suite: config.

Split from ``tests/test_realtime_client.py``; helpers in ``tests/_realtime_client_support.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import threading
from typing import Any

import pytest

from embodiment.realtime import client as rtc
from embodiment.realtime import wire
from tests._realtime_client_support import (
    FIXTURE,
    LIVE_GATEWAY,
    DeafServer,
    Rig,
    _gateway_up,
    _live_key,
    capabilities,
    codes,
    run,
)

# ── config resolution ────────────────────────────────────────────────────────


class TestConfigFromEnv:
    def test_the_embodiment_var_wins(self) -> None:
        cfg = rtc.RealtimeConfig.from_env(
            {"EMBODIMENT_GATEWAY_KEY": "a", "CULTURE_VLLM_API_KEY": "b"}
        )
        assert cfg.api_key == "a"

    def test_the_culture_var_is_the_fallback(self) -> None:
        cfg = rtc.RealtimeConfig.from_env({"CULTURE_VLLM_API_KEY": "b"})
        assert cfg.api_key == "b"

    def test_no_key_is_an_empty_string_not_an_error(self) -> None:
        assert rtc.RealtimeConfig.from_env({}).api_key == ""

    def test_the_gateway_url_is_overridable_by_env(self) -> None:
        cfg = rtc.RealtimeConfig.from_env({"EMBODIMENT_GATEWAY_URL": "http://other:9000"})
        assert cfg.gateway_url == "http://other:9000"

    def test_defaults_declare_the_rig(self) -> None:
        cfg = rtc.RealtimeConfig.from_env({})
        assert (cfg.language, cfg.aec_mode, cfg.input_sample_rate) == ("he", "aec", 24000)

    def test_every_wait_has_a_positive_default_deadline(self) -> None:
        cfg = rtc.RealtimeConfig.from_env({})
        assert cfg.discovery_deadline > 0
        assert cfg.handshake_deadline > 0
        assert cfg.close_deadline > 0


class TestLiveDial:
    """One real session against the rig's own gateway. Sends NO audio."""

    def test_reaches_session_created_and_closes(self) -> None:
        if not _gateway_up():
            pytest.skip(f"no gateway at {LIVE_GATEWAY}/capabilities")
        key = _live_key()
        if not key:
            pytest.skip("no EMBODIMENT_GATEWAY_KEY / CULTURE_VLLM_API_KEY set")

        async def go() -> tuple[bool, Any, Any]:
            ears = rtc.RealtimeEars(
                rtc.RealtimeConfig.from_env(
                    {"EMBODIMENT_GATEWAY_KEY": key, "EMBODIMENT_GATEWAY_URL": LIVE_GATEWAY}
                )
            )
            ok = await ears.connect()
            first = None
            if ok:
                with contextlib.suppress(StopAsyncIteration, asyncio.TimeoutError):
                    first = await asyncio.wait_for(anext(aiter(ears.events())), 15)
            report = await ears.close(deadline=5.0)
            assert not ears.dropped_frames
            assert key not in json.dumps(ears.status())
            return ok, first, report

        ok, first, report = run(go())
        assert ok is True, "the live gateway refused the session"
        assert isinstance(first, wire.SessionCreated)
        assert report.graceful is True


class TestTheAdvertIsReadStrictly:
    """``in`` matches too much. Only a list of tokens is an advert."""

    @pytest.mark.parametrize(
        "responsibilities",
        [
            "realtime_vad_session",  # a string CONTAINS the token
            {"realtime_vad_session": 1},  # a mapping is keyed by it
            None,
            17,
        ],
    )
    def test_a_non_list_responsibilities_field_is_an_absent_advert(
        self, responsibilities: Any
    ) -> None:
        body = {"stt": {"feasible": True, "responsibilities": responsibilities}}
        with Rig(caps_body=body) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.ADVERT_ABSENT]

    def test_a_tuple_shaped_list_still_reads(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config(realtime_url="http://127.0.0.1:1"))
            # Discovery passes; only the dial fails, which proves the advert read.
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.HANDSHAKE_FAILED]


class TestTheDropCountIsExact:
    def test_every_discarded_frame_is_counted(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config(max_queue_bytes=3200))
            for _ in range(100):
                ears.send_audio(b"\x00" * 1600)
            # The queue holds 2 frames; the other 98 were discarded.
            assert ears.queued_bytes == 3200
            assert ears.dropped_frames == 98
            assert ears.dropped_bytes == 98 * 1600

    def test_concurrent_capture_threads_lose_no_count(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config(max_queue_bytes=1600))
            per_thread = 500

            def pump() -> None:
                for _ in range(per_thread):
                    ears.send_audio(b"\x00" * 1600)

            threads = [threading.Thread(target=pump) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            sent = 4 * per_thread
            queued = ears.queued_bytes // 1600
            assert ears.dropped_frames + queued == sent


class TestTheLivenessClockIsOwned:
    def test_a_vanished_peer_is_noticed_inside_the_configured_bound(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            cfg = rig.config(
                realtime_url="",
                ping_interval=0.2,
                ping_timeout=0.2,
                close_handshake_timeout=0.2,
            )

            async def go() -> tuple[float, rtc.RealtimeEars, rtc.RealtimeConfig]:
                async with DeafServer(FIXTURE("session_created.json")) as deaf:
                    session = dataclasses.replace(cfg, realtime_url=deaf.origin())
                    ears = rtc.RealtimeEars(session)
                    assert await ears.connect() is True
                    started = asyncio.get_running_loop().time()
                    seen = [event async for event in ears.events()]
                    elapsed = asyncio.get_running_loop().time() - started
                    assert isinstance(seen[0], wire.SessionCreated)
                    await ears.close(deadline=1.0)
                    return elapsed, ears, session

            elapsed, ears, session = run(go())

        # The stream ENDED rather than raising, and said why, exactly once.
        assert codes(ears) == [rtc.SESSION_DROPPED]
        assert ears.connected is False

        # Every bound below is DERIVED FROM THE CONFIG THE CLIENT WAS GIVEN, not
        # written as a literal. An earlier version of this test asserted only
        # `elapsed < 3.0` and `>= 0.2`, which a client whose bound was two terms
        # instead of three would have passed — the test could not fail on the
        # claim it exists to make.
        floor = session.ping_interval + session.ping_timeout
        assert session.liveness_bound > floor, "the third term must be in the bound"

        # LOWER: the peer never pongs, so the keep-alive cannot give up before a
        # whole interval and a whole timeout have passed. Detecting sooner would
        # mean something other than this clock closed the socket.
        assert elapsed >= floor

        # UPPER: the close-handshake term is the remaining slack, plus scheduling
        # latency under a parallel test run.
        assert elapsed < session.liveness_bound + 2.0
        # And it was THIS session's clock, not the module default, and certainly
        # not the transport's inherited 20 + 20 + 10.
        assert elapsed < rtc.RealtimeConfig().liveness_bound

    def test_detection_tracks_the_configured_bound_term_by_term(self) -> None:
        """Raise ONE term and detection moves by exactly that much.

        The three-term claim asserted arithmetically above, measured instead:
        the only difference between the two runs is the close-handshake term,
        so the difference in detection time IS that term. A client whose bound
        were really two terms would show no difference at all.
        """

        def detect(close_handshake_timeout: float) -> float:
            with Rig(caps_body=capabilities()) as rig:

                async def go() -> float:
                    async with DeafServer(FIXTURE("session_created.json")) as deaf:
                        ears = rtc.RealtimeEars(
                            rig.config(
                                realtime_url=deaf.origin(),
                                ping_interval=0.2,
                                ping_timeout=0.2,
                                close_handshake_timeout=close_handshake_timeout,
                            )
                        )
                        assert await ears.connect() is True
                        started = asyncio.get_running_loop().time()
                        async for _ in ears.events():
                            pass
                        elapsed = asyncio.get_running_loop().time() - started
                        await ears.close(deadline=1.0)
                        return elapsed

                return run(go())

        short, long = detect(0.2), detect(0.8)
        moved = long - short
        assert 0.4 < moved < 1.0, f"detection moved {moved:.3f}s for a 0.6s term"

    def test_the_default_bound_is_a_spoken_turn_not_the_transport_default(self) -> None:
        cfg = rtc.RealtimeConfig()
        assert (cfg.ping_interval, cfg.ping_timeout, cfg.close_handshake_timeout) == (
            2.0,
            4.0,
            2.0,
        )
        assert cfg.liveness_bound == 8.0
        # The transport's own defaults sum to 20 + 20 + 10; anything near that
        # would mean this client inherited a clock instead of choosing one.
        assert cfg.liveness_bound <= 10.0

    def test_the_bound_sums_all_three_terms(self) -> None:
        cfg = rtc.RealtimeConfig(ping_interval=1.5, ping_timeout=2.5, close_handshake_timeout=0.5)
        assert cfg.liveness_bound == 4.5

    def test_the_close_handshake_term_is_not_forgotten(self) -> None:
        """The term that is easy to miss, pinned so it cannot be dropped."""
        two_terms = rtc.RealtimeConfig(ping_interval=1.0, ping_timeout=1.0)
        assert two_terms.liveness_bound > 2.0

    def test_status_publishes_the_bound_and_the_ages(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> dict[str, Any]:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    await anext(aiter(ears.events()))
                    snapshot = ears.status()
                    await ears.close()
                    return snapshot

            snapshot = run(go())
        assert snapshot["liveness_bound_s"] == 8.0
        assert snapshot["ping_interval_s"] == 2.0
        assert snapshot["ping_timeout_s"] == 4.0
        assert snapshot["close_handshake_timeout_s"] == 2.0
        assert 0.0 <= snapshot["last_event_age_s"] < 5.0
        assert json.dumps(snapshot)  # still JSON-safe

    def test_the_ages_are_absent_not_zero_before_a_session(self) -> None:
        ears = rtc.RealtimeEars()
        assert ears.last_event_age is None
        assert ears.latency is None
        assert ears.status()["last_event_age_s"] is None
        assert ears.status()["latency_s"] is None


class TestGracefulCannotDisagreeWithItsCauses:
    """``graceful`` is derived, so there is one source of truth, not two."""

    def test_it_is_not_a_field(self) -> None:
        assert "graceful" not in {f.name for f in dataclasses.fields(rtc.CloseReport)}

    @pytest.mark.parametrize(
        ("deadline_exceeded", "close_error", "expected"),
        [
            (False, False, True),
            (True, False, False),
            (False, True, False),
            (True, True, False),
        ],
    )
    def test_the_summary_follows_the_causes(
        self, deadline_exceeded: bool, close_error: bool, expected: bool
    ) -> None:
        report = rtc.CloseReport(deadline_exceeded=deadline_exceeded, close_error=close_error)
        assert report.graceful is expected
        assert report.to_dict()["graceful"] is expected

    def test_it_cannot_be_set_to_disagree(self) -> None:
        with pytest.raises(TypeError):
            rtc.CloseReport(graceful=True, close_error=True)  # type: ignore[call-arg]

    def test_to_dict_carries_both_causes(self) -> None:
        keys = set(rtc.CloseReport().to_dict())
        assert {"graceful", "deadline_exceeded", "close_error"} <= keys
        assert json.dumps(rtc.CloseReport().to_dict())
