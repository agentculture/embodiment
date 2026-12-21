"""Part of the ``test_realtime_client`` suite: discovery.

Split from ``tests/test_realtime_client.py``; helpers in ``tests/_realtime_client_support.py``.
"""

from __future__ import annotations

import asyncio
import json
import socket
from typing import Any, Callable

import pytest

from embodiment.realtime import client as rtc
from tests._realtime_client_support import (
    FIXTURE,
    MARKER_KEY,
    Rig,
    _reject,
    capabilities,
    codes,
    run,
)

# ── discovery ────────────────────────────────────────────────────────────────


class TestDiscovery:
    def test_an_absent_stt_role_yields_exactly_one_record(self) -> None:
        with Rig(caps_body={"cortex": {"role": "cortex"}}) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.ADVERT_ABSENT]
            assert ears.connected is False
            assert ears.degraded is True

    def test_an_stt_without_the_realtime_responsibility_is_an_absent_advert(self) -> None:
        with Rig(caps_body=capabilities(realtime=False)) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.ADVERT_ABSENT]

    def test_a_declared_off_lane_is_role_infeasible_and_names_the_peer(self) -> None:
        with Rig(
            caps_body=capabilities(feasible=False, hosted_by="http://thor.example:8000")
        ) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.ROLE_INFEASIBLE]
            assert "thor.example" in ears.degradations[0].reason

    def test_discovery_is_keyless(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config())
            run(ears.connect())
            assert rig.seen_authorization[0] is None

    def test_an_unreachable_gateway_yields_one_record(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            dead_port = probe.getsockname()[1]
        ears = rtc.RealtimeEars(
            rtc.RealtimeConfig(gateway_url=f"http://127.0.0.1:{dead_port}", api_key=MARKER_KEY)
        )
        assert run(ears.connect()) is False
        assert codes(ears) == [rtc.DISCOVERY_FAILED]

    def test_a_non_json_capabilities_body_yields_one_record(self) -> None:
        with Rig(caps_body="<html>a proxy login page</html>") as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.DISCOVERY_MALFORMED]

    def test_a_500_from_capabilities_yields_one_record(self) -> None:
        with Rig(caps_body={}, caps_status=500) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.DISCOVERY_FAILED]

    def test_a_json_array_capabilities_body_degrades(self) -> None:
        with Rig(caps_body="[1, 2, 3]") as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.DISCOVERY_MALFORMED]

    def test_a_dns_failure_yields_one_handshake_record(self) -> None:
        ears = rtc.RealtimeEars(
            rtc.RealtimeConfig(
                gateway_url="http://no-such-host.invalid:8001",
                api_key=MARKER_KEY,
                discovery_deadline=3.0,
            )
        )
        assert run(ears.connect()) is False
        assert codes(ears) == [rtc.DISCOVERY_FAILED]


class TestHandshakeRefusals:
    def _refused(self, reject: Callable[[Any, Any], Any]) -> rtc.RealtimeEars:
        with Rig(caps_body=capabilities(), ws_reject=reject) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    assert await ears.connect() is False
                    return ears

            return run(go())

    def test_404_role_infeasible_records_the_peer_origin(self) -> None:
        ears = self._refused(
            _reject(
                404,
                {
                    "error": {
                        "code": "role_infeasible",
                        "message": "not feasible on this machine",
                        "hosted_by": "http://thor.example:8000",
                    }
                },
            )
        )
        assert codes(ears) == [rtc.ROLE_INFEASIBLE]
        assert "http://thor.example:8000" in ears.degradations[0].reason

    def test_404_role_infeasible_without_a_peer_still_records_once(self) -> None:
        ears = self._refused(_reject(404, {"error": {"code": "role_infeasible"}}))
        assert codes(ears) == [rtc.ROLE_INFEASIBLE]

    def test_404_audio_not_configured(self) -> None:
        ears = self._refused(
            _reject(404, {"error": {"message": "realtime is not configured on this deployment"}})
        )
        assert codes(ears) == [rtc.AUDIO_NOT_CONFIGURED]

    def test_426_upgrade_required(self) -> None:
        ears = self._refused(_reject(426, {"error": {"message": "send an Upgrade handshake"}}))
        assert codes(ears) == [rtc.UPGRADE_REQUIRED]

    def test_401_unauthorized(self) -> None:
        ears = self._refused(_reject(401, {"error": {"message": "unauthorized"}}))
        assert codes(ears) == [rtc.UNAUTHORIZED]

    def test_an_unclassified_status_is_a_named_handshake_failure(self) -> None:
        ears = self._refused(_reject(503, {"error": {"message": "backend down"}}))
        assert codes(ears) == [rtc.HANDSHAKE_FAILED]

    def test_a_refusal_body_that_is_not_json_still_records_once(self) -> None:
        def process(connection: Any, request: Any) -> Any:
            return connection.respond(404, "<html>nope</html>")

        ears = self._refused(process)
        assert len(ears.degradations) == 1

    def test_a_socket_that_never_answers_hits_the_handshake_deadline(self) -> None:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            with Rig(caps_body=capabilities()) as rig:
                ears = rtc.RealtimeEars(
                    rig.config(realtime_url=f"http://127.0.0.1:{port}", handshake_deadline=0.35)
                )
                assert run(ears.connect()) is False
                assert codes(ears) == [rtc.HANDSHAKE_TIMEOUT]
        finally:
            listener.close()

    def test_a_dead_realtime_port_is_a_handshake_failure_not_a_timeout(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            dead = probe.getsockname()[1]
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config(realtime_url=f"http://127.0.0.1:{dead}"))
            assert run(ears.connect()) is False
            assert codes(ears) == [rtc.HANDSHAKE_FAILED]


# ── shutdown ─────────────────────────────────────────────────────────────────


class TestShutdown:
    def test_close_is_idempotent_and_reports_what_was_unfinished(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await asyncio.sleep(1.5)

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> tuple[Any, Any]:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    for _ in range(50):
                        ears.send_audio(b"\x00" * 1600)
                    first = await ears.close(deadline=1.0)
                    second = await ears.close(deadline=1.0)
                    return first, second

            first, second = run(go())
        assert first.queued_frames >= 0
        assert second.queued_frames == 0
        assert second.graceful is True  # already shut: nothing left to fail

    def test_close_without_a_connect_never_raises(self) -> None:
        with Rig(caps_body=capabilities()) as rig:
            ears = rtc.RealtimeEars(rig.config())
            report = run(ears.close())
            assert report.graceful is True

    def test_close_returns_within_its_deadline_on_a_wedged_peer(self) -> None:
        """A peer that accepts TCP and never speaks: connect fails, close is fast."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            with Rig(caps_body=capabilities()) as rig:

                async def go() -> tuple[float, rtc.RealtimeEars]:
                    ears = rtc.RealtimeEars(
                        rig.config(realtime_url=f"http://127.0.0.1:{port}", handshake_deadline=0.3)
                    )
                    assert await ears.connect() is False
                    started = asyncio.get_running_loop().time()
                    report = await ears.close(deadline=0.2)
                    assert report.graceful is True
                    return asyncio.get_running_loop().time() - started, ears

                elapsed, ears = run(go())
                assert elapsed < 2.0
                assert codes(ears) == [rtc.HANDSHAKE_TIMEOUT]
        finally:
            listener.close()


# ── the secret ───────────────────────────────────────────────────────────────


class TestTheKeyNeverLeaks:
    def _all_text(self, ears: rtc.RealtimeEars) -> str:
        parts = [repr(ears), repr(ears.config), json.dumps(ears.status())]
        parts += [json.dumps(d.to_dict()) for d in ears.degradations]
        parts += [repr(d) for d in ears.degradations]
        return "\n".join(parts)

    @pytest.mark.parametrize(
        "case",
        ["absent", "infeasible", "unreachable", "malformed", "refused", "connected"],
    )
    def test_no_surface_carries_the_key(self, case: str) -> None:
        if case == "unreachable":
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                dead = probe.getsockname()[1]
            ears = rtc.RealtimeEars(
                rtc.RealtimeConfig(gateway_url=f"http://127.0.0.1:{dead}", api_key=MARKER_KEY)
            )
            run(ears.connect())
            assert MARKER_KEY not in self._all_text(ears)
            return

        bodies = {
            "absent": {"cortex": {}},
            "infeasible": capabilities(feasible=False),
            "malformed": "not json",
            "refused": capabilities(),
            "connected": capabilities(),
        }
        reject = _reject(401, {"error": {"message": "nope"}}) if case == "refused" else None
        with Rig(caps_body=bodies[case], ws_reject=reject) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    await ears.close()
                    return ears

            ears = run(go())
        assert MARKER_KEY not in self._all_text(ears)

    def test_a_key_echoed_back_by_a_hostile_server_is_redacted_from_the_record(self) -> None:
        def process(connection: Any, request: Any) -> Any:
            return connection.respond(
                503, json.dumps({"error": {"message": f"your key {MARKER_KEY} is stale"}})
            )

        with Rig(caps_body=capabilities(), ws_reject=process) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    return ears

            ears = run(go())
        assert MARKER_KEY not in self._all_text(ears)
        assert rtc.REDACTED in ears.degradations[0].reason

    def test_the_config_repr_hides_the_key(self) -> None:
        assert MARKER_KEY not in repr(rtc.RealtimeConfig(api_key=MARKER_KEY))

    def test_a_transcript_never_enters_a_degradation_record(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await ws.send(FIXTURE("transcription_completed.json"))
            await ws.close(code=1011, reason="שלום גוון")

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> rtc.RealtimeEars:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    async for _ in ears.events():
                        pass
                    await ears.close()
                    return ears

            ears = run(go())
        assert "שלום" not in self._all_text(ears)
