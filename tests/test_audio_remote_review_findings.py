"""Part of the ``test_audio_remote`` suite: review findings.

Split from ``tests/test_audio_remote.py``; helpers in ``tests/_audio_remote_support.py``.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from embodiment.audio import remote as rt
from tests._audio_remote_support import (
    DEFAULT_SECRET,
    _abort_handshake_after_request,
    _authed_connect,
    _connect,
    _endpoint,
    _FakeClock,
    _FakeConnection,
    _FakeRequest,
    _retry_authed_connect,
    _run,
    _wait_until,
)

# ── Round 4: review findings ─────────────────────────────────────────────────


class TestRound4ReviewFindings:
    def test_aborted_handshake_after_approval_does_not_brick_the_endpoint(self) -> None:
        """Finding 1: a client that gets past ``process_request`` and then
        aborts before the ``101`` completes must not permanently occupy the
        one-peer-at-a-time claim. This is the exact scenario finding 1
        described: the old code left ``_connection_pending`` stuck True
        forever, and every later connection — even a legitimate, correctly
        authenticated one — got refused with "endpoint already has an active
        peer" until the process restarted.

        The ONE deliberately real-socket, real-wall-clock test in this file
        (round 6): a genuine raw-socket abort, a genuine retry against a
        genuine listening endpoint. Real time elapses here on purpose — the
        exact reclaim TIMING is proven separately and deterministically by
        ``TestRound6ReviewFindings``, with no sleeping at all; this test's
        job is only to prove the real system, wired together, really does
        recover. A short ``handshake_open_timeout`` keeps that real elapsed
        time small; ``_retry_authed_connect``'s generous attempt budget is
        the margin for a loaded CI box the round 6 brief asked for.

        Round 6: do not assert WHICH internal path released the claim.
        25 real runs under ``-n auto`` showed this resolving via either of
        two equally-valid paths, depending on nondeterministic OS-level TCP
        timing (whether the client's RST is processed before or after the
        server's attempted write of the ``101``): ``handshake_aborted_count``
        (``process_response``'s immediate detection, or the staleness
        backstop) OR ``unauthorized_connections`` (the doomed handshake
        actually completed, and ``_handle_connection`` ran for it just long
        enough to fail authentication instantly against an already-vanished
        peer, releasing the claim through its own ordinary ``finally``). The
        endpoint never bricked in any of those 25 runs — a real client
        always got through — so recovery via EITHER counter is the thing
        this test exists to prove; the previous version asserted only the
        first, and about 20-30% of runs took the second."""
        ep = _endpoint(handshake_open_timeout=0.3)
        ep.attach()
        try:

            async def scenario() -> None:
                await asyncio.to_thread(_abort_handshake_after_request, "127.0.0.1", ep.bound_port)
                ws = await _retry_authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    payload = json.loads(raw)
                    assert payload["type"] == "session.created"
                finally:
                    await ws.close()

            _run(scenario())
            status = ep.status()
            recovered_via_either_path = (
                status["handshake_aborted_count"] + status["unauthorized_connections"]
            )
            assert recovered_via_either_path >= 1
        finally:
            ep.close(2.0)

    def test_second_connection_while_first_is_mid_auth_is_still_refused_busy(self) -> None:
        """The staleness backstop must never fire while a REAL handler is
        actively running a connection through authentication — round 2's
        "refused even mid-auth" guarantee stays true with the round 4 fix in
        place, for as long as ``auth_deadline`` allows, regardless of how
        short ``handshake_open_timeout`` is configured.

        Round 6: made deterministic. The claim's immunity to staleness once
        a real handler is running it (:meth:`_handle_connection` clears
        ``_connection_pending_since`` at entry) does not depend on how much
        TIME passes, only on that boolean — so instead of really sleeping
        past the bound, the injected fake clock jumps by a huge amount. A
        REAL first connection still completes a REAL handshake (this test
        still proves the guard against real ``_handle_connection`` entry
        timing, not just against the clock), but nothing here waits on a
        real wall clock for its assertion to hold."""
        clock = _FakeClock(start=5000.0)
        ep = _endpoint(auth_deadline=3.0, clock=clock)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import InvalidStatus

                first = await _connect(ep.bound_port)  # handshake completes; holds the claim
                try:
                    await _wait_until(lambda: ep._connection_pending_since is None, timeout=2.0)
                    # Jump the fake clock far past ANY bound this endpoint
                    # could ever be configured with — if the fix wrongly
                    # treated an ACTIVE handler's claim as stale, this second
                    # dial-in would now succeed regardless.
                    clock.advance(10_000.0)
                    with pytest.raises(InvalidStatus) as excinfo:
                        await _connect(ep.bound_port)
                    assert excinfo.value.response.status_code == 503
                finally:
                    await first.close()

            _run(scenario())
            assert ep.status()["rejected_busy_count"] >= 1
            assert ep.status()["handshake_aborted_count"] == 0
        finally:
            ep.close(2.0)

    def test_process_response_never_clears_a_different_connections_claim(self) -> None:
        """Ownership guard, unit-level: a late ``process_response`` callback
        for a connection that is NOT the CURRENT pending owner — e.g. it was
        already superseded by the staleness backstop reclaiming the slot for
        a newer connection — must never clear that newer, still-legitimate
        claim."""
        from websockets.protocol import State

        clock = _FakeClock(start=100.0)
        ep = _endpoint(clock=clock)
        try:
            stale_owner = _FakeConnection(State.CLOSED)  # the old, aborted connection
            current_owner = _FakeConnection(State.CONNECTING)  # claimed by someone else since

            ep._connection_pending = True
            ep._pending_connection = current_owner
            ep._connection_pending_since = clock()

            ep._process_response(stale_owner, None, None)  # a late, unrelated callback

            assert ep._connection_pending is True
            assert ep._pending_connection is current_owner
            assert ep.status()["handshake_aborted_count"] == 0
        finally:
            ep.close(2.0)

    def test_a_second_fault_out_of_serve_after_a_bind_failure_is_still_counted(self) -> None:
        """Finding 2: the old ``_run`` guard recorded only the FIRST fault out
        of ``_serve`` (via ``if self._bind_error is None``); a SECOND one —
        simulated here by making the server thread raise twice, the second
        time after a bind failure was already recorded — left no trace
        anywhere. Every fault must be counted, even once a degradation is
        already on record."""
        ep = _endpoint()
        ep._bind_error = rt.EndpointDegradation(rt.DEGRADED_BIND_FAILED, "seeded")

        class _Boom:
            def __call__(self, *_a: Any, **_kw: Any) -> None:
                raise RuntimeError("second fault, after a bind failure was already recorded")

        # Drive _run directly (off any real thread) with a _serve stand-in
        # that raises — exactly the "a second fault after the first" shape
        # finding 2 described, without needing a real doomed asyncio.run.
        import threading as _threading

        ready = _threading.Event()
        original_serve = ep._serve
        ep._serve = _Boom()  # type: ignore[method-assign]
        try:
            ep._run(ready)
        finally:
            ep._serve = original_serve  # type: ignore[method-assign]

        assert ep.status()["server_thread_fault_count"] == 1
        assert ep._bind_error is not None
        assert ep._bind_error.code == rt.DEGRADED_BIND_FAILED  # the FIRST fault, kept

    def test_control_send_burst_against_a_never_reading_peer_is_bounded(self) -> None:
        """Finding 3: a burst of ``session.update`` control replies against a
        peer that stops reading must not pile up one fire-and-forget send
        task per message without limit — a NEW send past the cap is dropped
        and counted, never queued."""
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await asyncio.wait_for(ws.recv(), timeout=5.0)  # session.created
                    # Stop reading entirely — every control reply from here
                    # on has nowhere to drain to, exactly what floods
                    # _enqueue_control's fire-and-forget tasks.
                    for _ in range(200):
                        await ws.send(json.dumps({"type": "session.update", "session": {}}))
                    # Round 6 (a third flaky test, found by this task's own
                    # repro): wait for the server to actually have DECODED
                    # all 200 sends, not just for the FIRST dropped reply —
                    # closing the socket the instant one drop is observed
                    # can race the server's own read loop under load, tearing
                    # the connection down before it finishes draining bytes
                    # already in flight, undercounting session_updates_received.
                    await _wait_until(
                        lambda: (
                            ep.status()["session_updates_received"] == 200
                            and ep.status()["control_sends_dropped"] > 0
                        ),
                        timeout=10.0,
                    )
                finally:
                    await ws.close()

            _run(scenario())
            status = ep.status()
            assert status["control_sends_dropped"] > 0
            assert status["session_updates_received"] == 200  # every one was still DECODED
        finally:
            ep.close(2.0)


# ── Round 5: the coordinator's own probe found the default bound too large ──


class TestRound5ReviewFindings:
    def test_default_handshake_bound_is_derived_not_inherited(self) -> None:
        """Pins round 5: the pre-round-5 default (10 s open_timeout + 1 s
        margin = 11 s) let one aborted handshake refuse every legitimate peer
        for up to 11 s. An HTTP upgrade over a LAN/tailnet is one round trip,
        so the new default is sized against that, not the library's own
        unstated 10 s."""
        ep = _endpoint()
        try:
            assert ep.config.handshake_open_timeout == 3.0
            assert rt._PENDING_CLAIM_MARGIN_S == 0.5
        finally:
            ep.close(2.0)

    def test_rejected_busy_count_is_exposed_beside_handshake_aborted_count(self) -> None:
        """The coordinator's probe went looking for this key and didn't find
        it under its OLD name (``connections_rejected_busy``, round 4) —
        renamed and moved next to its sibling counter."""
        ep = _endpoint()
        try:
            status = ep.status()
            assert "rejected_busy_count" in status
            assert "handshake_aborted_count" in status
            assert status["rejected_busy_count"] == 0
            assert status["handshake_aborted_count"] == 0
        finally:
            ep.close(2.0)


# ── Round 6: two real-socket tests were flaky under load; see the module ────
# ── docstring's round 6 note for the diagnosis (test, not mechanism).    ────


class TestRound6ReviewFindings:
    def test_default_bound_reclaims_deterministically_at_its_own_boundary(self) -> None:
        """Round 6 replacement for a real-socket, real-sleep reproduction
        that was flaky under load (5/25 runs in one measured batch): NOT
        because the mechanism bricked (every failing run had already
        connected successfully by the time the assertion ran), but because a
        real aborted TCP handshake can be cleaned up by either of two valid
        paths depending on OS-level timing, and because racing a real
        ~3.5 s wall-clock bound against a loaded ``-n auto`` box is itself an
        unforced source of slowness and jitter this claim does not need.

        This proves the SAME claim — the plain, unoverridden default bound
        recovers a claim, not up to the old 11 s — deterministically: the
        endpoint's real default config (no ``handshake_open_timeout``
        override) drives ``_process_request`` directly against fake
        connections and an injected, manually-advanced clock. Real socket
        I/O and real end-to-end recovery are covered separately by
        ``TestRound4ReviewFindings``'s one deliberately real-time test."""
        from websockets.protocol import State

        clock = _FakeClock(start=9000.0)
        ep = _endpoint(clock=clock)  # the actual shipped defaults: no override
        try:
            request = _FakeRequest()
            holder = _FakeConnection(State.CONNECTING)
            assert ep._process_request(holder, request) is None  # claims the slot

            # Just under the real default bound (3.0 + 0.5 = 3.5 s): still refused.
            clock.advance(3.49)
            refused = ep._process_request(_FakeConnection(State.CONNECTING), request)
            assert refused is not None
            assert ep.status()["rejected_busy_count"] == 1
            assert ep.status()["handshake_aborted_count"] == 0

            # Just over it: reclaimed.
            clock.advance(0.02)  # total 3.51 s
            reclaimer = _FakeConnection(State.CONNECTING)
            approved = ep._process_request(reclaimer, request)
            assert approved is None
            assert ep.status()["handshake_aborted_count"] == 1
            assert ep._pending_connection is reclaimer
        finally:
            ep.close(2.0)

    def test_a_custom_bound_reclaims_at_its_own_boundary_too(self) -> None:
        """The seam is general, not just correct for the one pair of numbers
        the default happens to be: an operator-configured
        ``handshake_open_timeout`` drives the same boundary, still with zero
        real time elapsed."""
        from websockets.protocol import State

        clock = _FakeClock(start=42.0)
        ep = _endpoint(handshake_open_timeout=1.2, clock=clock)
        try:
            request = _FakeRequest()
            assert ep._process_request(_FakeConnection(State.CONNECTING), request) is None

            clock.advance(1.2 + 0.5 - 0.01)  # just under this endpoint's own bound
            assert ep._process_request(_FakeConnection(State.CONNECTING), request) is not None
            assert ep.status()["handshake_aborted_count"] == 0

            clock.advance(0.02)  # now just over it
            assert ep._process_request(_FakeConnection(State.CONNECTING), request) is None
            assert ep.status()["handshake_aborted_count"] == 1
        finally:
            ep.close(2.0)

    def test_clock_defaults_to_real_monotonic_time(self) -> None:
        """The injection seam must not change production behaviour when
        nobody uses it — the default is the real clock, not a fake one left
        in by accident."""
        ep = _endpoint()
        try:
            assert ep._clock is time.monotonic
        finally:
            ep.close(2.0)


class TestProtocolConformance:
    def test_isinstance_audio_endpoint(self) -> None:
        from embodiment.audio.endpoint import AudioEndpoint

        ep = _endpoint()
        assert isinstance(ep, AudioEndpoint)
        ep.close(2.0)

    def test_sample_rate_is_24000(self) -> None:
        """Pins t14 round 3: the browser delivers pcm16 already at the fixed
        24 kHz wire rate, never resampled — so ``sample_rate`` reports exactly
        that, not a measurement (duck-typed against ``realtime/t7``'s protocol
        member, not merged into this branch)."""
        ep = _endpoint()
        assert ep.sample_rate == 24000
        ep.close(2.0)
