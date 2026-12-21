"""Part of the ``test_realtime_client`` suite: close.

Split from ``tests/test_realtime_client.py``; helpers in ``tests/_realtime_client_support.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import urllib.error
import urllib.request
from typing import Any

from embodiment import safe_reason
from embodiment.realtime import client as rtc
from tests._realtime_client_support import (
    FIXTURE,
    MARKER_KEY,
    Rig,
    _RaisingSocket,
    capabilities,
    codes,
    run,
)

# ── the exception sanitiser ──────────────────────────────────────────────────


class TestNoExceptionMessageReachesARecord:
    """Every exception-derived reason goes through ``describe_exception``.

    ``tests/test_safe_reason.py``'s AST guard proves the *shape* — no
    ``str(exc)``, no ``{exc}`` — over ``client.py``, which it now scans because
    ``client.py`` imports ``safe_reason``. These prove the *effect*, with a
    marker planted where a real server would put text: a gateway's HTTP reason
    phrase, and a WebSocket close reason.
    """

    MARKER = "ZZSPEECHMARKERZZ"

    def test_a_hostile_http_reason_phrase_does_not_reach_the_record(self) -> None:
        # urllib puts the reason phrase straight into HTTPError's message, so
        # this is exactly the path where a server's text becomes a client's
        # exception. Before adoption the reason read
        # "HTTPError: HTTP Error 500: Internal <marker> Failure".
        with Rig(
            caps_body={}, caps_status=500, caps_reason=f"Internal {self.MARKER} Failure"
        ) as rig:
            ears = rtc.RealtimeEars(rig.config())
            assert run(ears.connect()) is False

        assert codes(ears) == [rtc.DISCOVERY_FAILED]
        reason = ears.degradations[0].reason
        assert self.MARKER not in reason
        # The facts survive: the class, the status, the withheld length, and a
        # fingerprint to correlate two occurrences of the same fault.
        assert "HTTPError" in reason
        assert "status=500" in reason
        assert "chars" in reason
        assert "fp:" in reason

    def test_the_plant_is_real(self) -> None:
        """The marker really does reach the exception — so the test can fail."""
        with Rig(
            caps_body={}, caps_status=500, caps_reason=f"Internal {self.MARKER} Failure"
        ) as rig:
            caught: list[str] = []
            try:
                urllib.request.urlopen(f"{rig.origin}/capabilities", timeout=5)  # nosec B310
            except urllib.error.HTTPError as exc:
                caught.append(str(exc))
        assert caught
        assert self.MARKER in caught[0]

    def test_a_close_reason_carrying_speech_does_not_reach_the_record(self) -> None:
        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            # A close reason is server-chosen text. On THIS wire the server is
            # holding a transcript.
            await ws.close(code=1011, reason=f"bridge died {self.MARKER}")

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

        assert codes(ears) == [rtc.SESSION_DROPPED]
        reason = ears.degradations[0].reason
        assert self.MARKER not in reason
        assert "ConnectionClosedError" in reason
        assert "fp:" in reason

    def test_the_same_fault_twice_carries_the_same_fingerprint(self) -> None:
        """What the fingerprint buys: correlation without the text."""

        def one() -> str:
            with Rig(caps_body={}, caps_status=503, caps_reason="Overloaded") as rig:
                ears = rtc.RealtimeEars(rig.config())
                run(ears.connect())
                return ears.degradations[0].reason

        first, second = one(), one()
        assert first.split("fp:")[1] == second.split("fp:")[1]

    def test_the_reason_bound_can_hold_a_whole_description(self) -> None:
        """A truncation that clips the fingerprint loses the correlation."""
        assert rtc._MAX_REASON_LEN > safe_reason.MAX_DESCRIPTION_CHARS

    def test_a_refusal_body_still_rides_the_other_sanitiser(self) -> None:
        """A gateway's JSON body is not an exception; ``_safe`` still owns it."""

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
        reason = ears.degradations[0].reason
        assert MARKER_KEY not in reason
        assert rtc.REDACTED in reason
        # It came from the BODY, not from the exception, so it is prose and not
        # a description — the two lanes stay distinguishable.
        assert "fp:" not in reason


class TestACloseThatFailedSaysSo:
    """A host reading only the report must not be told a bad close went well.

    The defect this pins: ``close()`` recorded ``realtime-close-incomplete`` on
    the ledger when the socket's own ``close()`` raised, and still returned
    ``graceful=True``. A report that needs the ledger to be corroborated is a
    report that will be believed without it.

    **Honest note on the trigger.** The review described this as reachable when
    a peer vanishes mid-session and the caller then closes. Measured here, it is
    not: `websockets`' ``close()`` is idempotent and returns cleanly on an
    already-dropped connection, in both the deaf-peer and server-1011 cases
    (``test_the_natural_drop_path_does_not_actually_raise`` pins that, so the
    claim stays checked rather than remembered). The handler is genuinely
    defensive — a ``RuntimeError`` from a closed loop, a transport that wraps
    its socket differently — so the socket is injected rather than provoked.
    """

    def _closed_with(self, error: BaseException) -> tuple[Any, rtc.RealtimeEars]:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> tuple[Any, rtc.RealtimeEars]:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    assert await ears.connect() is True
                    real = ears._ws
                    ears._ws = _RaisingSocket(error)
                    report = await ears.close(deadline=1.0)
                    with contextlib.suppress(Exception):
                        await real.close()
                    return report, ears

            return run(go())

    def test_an_oserror_from_close_reaches_the_report(self) -> None:
        report, ears = self._closed_with(OSError(104, "Connection reset by peer"))
        assert report.close_error is True
        assert report.graceful is False
        # and it is DISTINGUISHABLE from the other way a close can fail
        assert report.deadline_exceeded is False
        assert codes(ears).count(rtc.CLOSE_INCOMPLETE) == 1

    def test_a_runtime_error_from_close_reaches_the_report(self) -> None:
        report, ears = self._closed_with(RuntimeError("Event loop is closed"))
        assert report.close_error is True
        assert report.graceful is False
        assert codes(ears).count(rtc.CLOSE_INCOMPLETE) == 1

    def test_the_report_alone_is_enough(self) -> None:
        """A host that never reads the ledger still learns the close failed."""
        report, _ = self._closed_with(OSError("broken"))
        assert report.to_dict()["graceful"] is False
        assert report.to_dict()["close_error"] is True

    def test_the_failing_close_still_leaves_the_ears_shut(self) -> None:
        report, ears = self._closed_with(OSError("broken"))
        assert report.graceful is False
        assert ears.connected is False
        # Idempotent: a second close has nothing left to fail.
        assert run(ears.close()).graceful is True

    def test_a_writer_teardown_that_raises_reaches_the_report(self) -> None:
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> tuple[Any, rtc.RealtimeEars]:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    real_writer = ears._writer
                    assert real_writer is not None
                    real_writer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await real_writer

                    async def explode() -> None:
                        raise RuntimeError("teardown went wrong")

                    ears._writer = asyncio.get_running_loop().create_task(explode())
                    await asyncio.sleep(0)
                    report = await ears.close(deadline=1.0)
                    return report, ears

            report, ears = run(go())
        assert report.close_error is True
        assert report.graceful is False
        assert codes(ears).count(rtc.CLOSE_INCOMPLETE) == 1

    def test_a_writer_that_ignores_cancellation_is_a_missed_deadline(self) -> None:
        """The writer teardown has its own deadline branch, distinct from the
        socket's: a writer that swallows its cancel and keeps running is
        reported as ``deadline_exceeded``, not as ``close_error``."""
        with Rig(caps_body=capabilities()) as rig:

            async def go() -> tuple[Any, rtc.RealtimeEars]:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    real_writer = ears._writer
                    assert real_writer is not None
                    real_writer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await real_writer

                    async def stubborn() -> None:
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.sleep(10)
                        await asyncio.sleep(10)

                    stuck = asyncio.get_running_loop().create_task(stubborn())
                    ears._writer = stuck
                    await asyncio.sleep(0)
                    report = await ears.close(deadline=0.2)
                    stuck.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await stuck
                    return report, ears

            report, ears = run(go())
        assert report.deadline_exceeded is True
        assert report.close_error is False
        assert report.graceful is False
        assert rtc.CLOSE_INCOMPLETE in codes(ears)

    def test_a_missed_deadline_is_the_other_cause_not_this_one(self) -> None:
        class _Wedged:
            latency = 0.0

            async def close(self) -> None:
                await asyncio.sleep(10)

        with Rig(caps_body=capabilities()) as rig:

            async def go() -> Any:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    real = ears._ws
                    ears._ws = _Wedged()
                    report = await ears.close(deadline=0.2)
                    with contextlib.suppress(Exception):
                        await real.close()
                    return report

            report = run(go())
        assert report.deadline_exceeded is True
        assert report.close_error is False
        assert report.graceful is False

    def test_finding13_the_socket_close_gets_only_what_the_writer_left(self) -> None:
        """Review finding 13: `_reap_writer` and `_close_socket` each got the
        FULL budget, so a writer that ate the whole deadline plus a wedged
        socket made close() take 2x its deadline, while the daemon waits
        `close_bound + grace`. The second wait gets what is left."""

        class _Wedged:
            latency = 0.0

            async def close(self) -> None:
                await asyncio.sleep(10)

        with Rig(caps_body=capabilities()) as rig:

            async def go() -> tuple[Any, rtc.RealtimeEars, float]:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    real_writer = ears._writer
                    assert real_writer is not None
                    real_writer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await real_writer
                    real_ws = ears._ws

                    async def stubborn() -> None:
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.sleep(10)
                        await asyncio.sleep(10)

                    stuck = asyncio.get_running_loop().create_task(stubborn())
                    ears._writer = stuck
                    ears._ws = _Wedged()
                    await asyncio.sleep(0)
                    t0 = time.perf_counter()
                    report = await ears.close(deadline=0.3)
                    elapsed = time.perf_counter() - t0
                    stuck.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await stuck
                    with contextlib.suppress(Exception):
                        await real_ws.close()
                    return report, ears, elapsed

            report, ears, elapsed = run(go())
        assert elapsed < 0.45, f"close(0.3) took {elapsed:.2f} s — two full budgets"
        assert report.deadline_exceeded is True
        assert report.close_error is False
        assert codes(ears).count(rtc.CLOSE_INCOMPLETE) == 1

    def test_the_natural_drop_path_does_not_actually_raise(self) -> None:
        """The measurement behind this class's docstring, kept executable."""

        async def handler(ws: Any) -> None:
            await ws.send(FIXTURE("session_created.json"))
            await ws.close(code=1011, reason="bridge died")

        with Rig(caps_body=capabilities(), handler=handler) as rig:

            async def go() -> Any:
                async with rig.websocket():
                    ears = rtc.RealtimeEars(rig.config(realtime_url=rig.ws_origin()))
                    await ears.connect()
                    async for _ in ears.events():
                        pass
                    return await ears.close(deadline=1.0)

            report = run(go())
        assert report.close_error is False
        assert report.graceful is True
