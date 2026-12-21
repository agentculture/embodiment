"""``RemoteEndpoint`` — the browser ear, driven against a real socket (task ``t14``).

Every test here runs a real ``websockets`` server (``RemoteEndpoint`` itself,
bound to ``127.0.0.1:0`` so tests never collide on a fixed port) and a real
``websockets`` client dialing it — no mock transport. ``tests/conftest.py``
points ``TMPDIR``/``HOME`` at a scratch dir for the whole suite; this module
writes nothing to disk itself.

No ``pytest-asyncio`` in this repo's dev set (see ``tests/test_realtime_client.py``),
so every async body runs under an explicit ``asyncio.run``.

Round 2: authentication moved off the connect URL
-----------------------------------------------------
The coordinator corrected the brief after driving round-1's build
(``8109e7b``) with a real client: a query-string secret lands in proxy
access logs, browser history and ``Referer`` headers, so the handshake now
carries no credential at all. The WebSocket handshake completes bare, and the
FIRST JSON message on the socket must be ``{"type": "auth", "secret": ...}``
— checked before any other message, audio included, is processed. Every test
below that used to put the secret on the connect URL now sends it as that
first message instead; ``TestAuthenticationGate`` and the secret-in-URL
attack tests are new/rewritten for this round.

Fixture provenance
-------------------
``tests/fixtures/realtime/inbound_audio_append.jsonl`` is a synthetic,
NEW (this task's own) fixture — distinct from the server->client fixtures
task ``t6`` recorded under the same directory (that directory's README
documents only those; this file documents its own, since only *new* files
may be added there per this task's brief). Its first line is the
``{"type": "auth", ...}`` message every connection must send first (round 2);
the rest is shaped exactly as
``embodiment.realtime.wire.encode_audio_append``/``encode_session_update``
themselves produce (``{"type": ..., "audio": ...}`` /
``{"type": "session.update", "session": {"language": ...}}``) — a real
browser client built against ``wire.py``'s encoders emits exactly this
envelope. One line is a ``session.update``, two carry 16 bytes of
deterministic, clearly-synthetic PCM16 (``bytes(range(16))`` and
``bytes(range(16, 32))`` — never real audio), and one is an
``input_audio_buffer.append`` with a zero-byte payload, exercising
``wire.py``'s own documented rule that an empty buffer is a valid frame.

Round 5: the round-4 default bound was too large
--------------------------------------------------
The coordinator's own probe against the merged round-4 fix found the
endpoint no longer bricked, but the pre-round-5 defaults
(``handshake_open_timeout`` 10 s + ``_PENDING_CLAIM_MARGIN_S`` 1 s) meant one
aborted handshake still refused every legitimate peer for up to 11 s.
``TestRound5ReviewFindings`` pins the new defaults (3.0 s / 0.5 s, derived
from "an HTTP upgrade over a LAN/tailnet is one round trip" rather than
inherited from the library's own unstated 10 s) and proves an aborted
handshake recovers in low single digits of seconds using the plain,
unoverridden defaults — not just the short test-only overrides round 4's own
tests used. The probe also could not find a ``rejected_busy_count`` key;
what existed was named ``connections_rejected_busy`` — renamed and moved
beside ``handshake_aborted_count`` in :meth:`~embodiment.audio.remote.RemoteEndpoint.status`,
and every test that read the old key name is updated here too.

Round 6: two real-socket, real-wall-clock tests were flaky under load
---------------------------------------------------------------------
25 runs each under ``-n auto``: ``TestRound4ReviewFindings``'s
"does not brick" test and ``TestRound5ReviewFindings``'s "recovers quickly"
test both failed intermittently (7/25 and 5/25 respectively in one
measured batch), always the same way —
``assert ep.status()["handshake_aborted_count"] >= 1`` with the count at
``0``, in a run where the retried connect had ALREADY succeeded and
received ``session.created`` moments earlier. That ruled out a bricked
endpoint (a real client always eventually got through, every time, across
both batches) and pointed at the test's assertion instead: a connection
approved by ``process_request`` and then aborted can be cleaned up by
EITHER of two equally-valid paths — ``process_response``'s immediate
detection or the staleness backstop in ``process_request`` (both count
``handshake_aborted_count``) — OR, when the OS-level race resolves the
other way and the doomed handshake actually completes to ``OPEN``, by
``_handle_connection`` running for it, failing authentication instantly
(the peer is already gone), and releasing the claim through its own
ordinary ``finally`` — counted under ``unauthorized_connections``, never
``handshake_aborted_count``. Which path fires is genuine, expected TCP
timing nondeterminism (whether a peer's RST is processed by the kernel
before or after the server's attempted write), not a bug; pinning ONE of
the two paths was the test's mistake.

The fix has two parts:

1. A new dependency-injected ``clock`` argument on ``RemoteEndpoint``
   (default :func:`time.monotonic`) lets the staleness backstop's TIMING
   claim be driven deterministically, with zero real sleeping —
   ``TestRound6ReviewFindings`` calls ``_process_request`` directly against
   fake connections and a :class:`_FakeClock`, proving the exact reclaim
   boundary (refused just under the bound, reclaimed just over it) with no
   real socket and no possibility of the OS-timing race above ever
   entering into it at all.
2. The one remaining real-socket, real-wall-clock test
   (``TestRound4ReviewFindings::test_aborted_handshake_after_approval_does_not_brick_the_endpoint``)
   keeps proving the actual end-to-end claim — a real aborted TCP handshake
   really does get cleaned up and a real client really does get through —
   but now accepts EITHER valid recovery path, stated in its own docstring,
   with a generous, explicitly-margined real-time ceiling for a loaded CI
   box."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from embodiment.audio import remote as rt
from embodiment.realtime import wire
from tests._audio_remote_support import (
    DEFAULT_SECRET,
    MARKER_SECRET,
    _authed_connect,
    _connect,
    _connect_with_url_secret,
    _endpoint,
    _load_fixture_lines,
    _run,
    _wait_until,
)

# ── AC1: a recorded lobes-wire fixture drives the endpoint end to end ───────


class TestFixtureDrivesFrames:
    def test_fixture_frames_reach_on_frame_callback_in_order(self) -> None:
        ep = _endpoint()
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.attach()
        try:
            assert ep.status()["degradation"] is None

            async def scenario() -> None:
                ws = await _connect(ep.bound_port)
                try:
                    events = _load_fixture_lines()
                    await ws.send(json.dumps(events[0]))  # the auth event
                    # Round 4 finding 4: a broken first send used to go
                    # unnoticed here — assert it's really session.created.
                    created = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                    assert created["type"] == "session.created"
                    for event in events[1:]:
                        await ws.send(json.dumps(event))
                    await _wait_until(lambda: len(received) == 3)
                finally:
                    await ws.close()

            _run(scenario())

            expected = [
                bytes(range(16)),
                bytes(range(16, 32)),
                b"",
            ]
            assert received == expected
        finally:
            ep.close(2.0)

    def test_frames_are_the_same_bytes_shape_a_host_endpoint_delivers(self) -> None:
        """``on_frame`` receives ``bytes`` — the same ``FrameCallback`` contract
        ``embodiment.audio.host.HostEndpoint`` delivers through (pcm16 bytes, no
        wrapper object), so a caller wired to one endpoint needs no change to
        read the other."""
        ep = _endpoint()
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.attach()
        try:

            async def scenario() -> None:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    await ws.send(wire.encode_audio_append(b"\x01\x02\x03\x04"))
                    await _wait_until(lambda: len(received) == 1)
                finally:
                    await ws.close()

            _run(scenario())
            assert received == [b"\x01\x02\x03\x04"]
            assert all(isinstance(frame, bytes) for frame in received)
        finally:
            ep.close(2.0)


# ── AC2: a connection without a valid secret is refused before any audio is accepted ──


class TestAuthenticationGate:
    def test_no_auth_message_inside_the_deadline_is_refused_1008(self) -> None:
        ep = _endpoint(auth_deadline=0.3)
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                ws = await _connect(ep.bound_port)  # handshake succeeds; no auth message sent
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError) as excinfo:
                    await asyncio.wait_for(pending, timeout=2.0)
                assert excinfo.value.rcvd is not None
                assert excinfo.value.rcvd.code == 1008

            _run(scenario())
            status = ep.status()
            assert status["frames_received"] == 0
            assert status["unauthorized_connections"] == 1
            assert received == []
        finally:
            ep.close(2.0)

    def test_wrong_secret_is_refused_1008_and_reason_never_carries_the_guess(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                ws = await _authed_connect(ep.bound_port, MARKER_SECRET)
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError) as excinfo:
                    await asyncio.wait_for(pending, timeout=2.0)
                assert excinfo.value.rcvd.code == 1008

            _run(scenario())
            status = ep.status()
            assert status["unauthorized_connections"] == 1
            blob = json.dumps(status)
            assert MARKER_SECRET not in blob
            assert ep.config.secret not in blob
        finally:
            ep.close(2.0)

    def test_malformed_first_message_is_refused_never_treated_as_audio(self) -> None:
        ep = _endpoint()
        received: list[bytes] = []
        ep.start_capture(received.append)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                ws = await _connect(ep.bound_port)
                # A real audio frame arrives BEFORE any auth: still refused, never processed.
                await ws.send(wire.encode_audio_append(b"should-never-arrive"))
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError) as excinfo:
                    await asyncio.wait_for(pending, timeout=2.0)
                assert excinfo.value.rcvd.code == 1008

            _run(scenario())
            assert received == []
            assert ep.status()["frames_received"] == 0
            assert ep.status()["unauthorized_connections"] == 1
        finally:
            ep.close(2.0)

    def test_valid_secret_is_accepted_and_receives_session_created(self) -> None:
        ep = _endpoint()
        ep.attach()
        try:

            async def scenario() -> tuple[str, ...]:
                ws = await _authed_connect(ep.bound_port, DEFAULT_SECRET)
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    return (raw,)
                finally:
                    await ws.close()

            (raw,) = _run(scenario())
            payload = json.loads(raw)
            assert payload["type"] == "session.created"
            assert payload["config"]["input_sample_rate"] == wire.INPUT_SAMPLE_RATE
        finally:
            ep.close(2.0)

    def test_no_secret_configured_refuses_everything_fail_closed_pre_handshake(self) -> None:
        ep = _endpoint(secret="")
        ep.attach()
        try:
            assert ep.status()["degradation"]["code"] == rt.DEGRADED_NO_SECRET

            async def scenario() -> None:
                from websockets.exceptions import InvalidStatus

                with pytest.raises(InvalidStatus) as excinfo:
                    await _connect(ep.bound_port)
                assert excinfo.value.response.status_code == 503

            _run(scenario())
        finally:
            ep.close(2.0)

    def test_secret_in_url_is_ignored_for_auth_and_only_counted(self) -> None:
        """A right OR wrong secret on the URL grants nothing — round 2's whole point."""
        ep = _endpoint(auth_deadline=0.3)
        ep.attach()
        try:

            async def scenario() -> None:
                from websockets.exceptions import ConnectionClosedError

                # The URL carries the CORRECT secret, but no first-message auth follows.
                ws = await _connect_with_url_secret(ep.bound_port, DEFAULT_SECRET)
                pending = ws.recv()
                with pytest.raises(ConnectionClosedError) as excinfo:
                    await asyncio.wait_for(pending, timeout=2.0)
                assert excinfo.value.rcvd.code == 1008

            _run(scenario())
            status = ep.status()
            # Both are counted: the URL leak AND the fact it bought no auth.
            # ``status()["degradation"]`` holds only the MOST RECENT of the two
            # (the later auth timeout), which is why this asserts the counters
            # rather than that single slot.
            assert status["secret_in_url_count"] == 1
            assert status["unauthorized_connections"] == 1  # the URL secret bought nothing
        finally:
            ep.close(2.0)


# ── AC3: README states v1 ships no robot support, the seam is what ships ────


class TestReadmeStatesTheSeam:
    def test_readme_has_the_no_robot_seam_section(self) -> None:
        readme = Path(__file__).parent.parent / "README.md"
        text = readme.read_text(encoding="utf-8")
        lower = text.lower()
        assert "no robot support" in lower or "no robot" in lower
        assert "seam" in lower
        assert "audio/remote.py" in text or "remote.py" in text

    def test_readme_no_longer_tells_a_client_to_put_the_secret_on_the_url(self) -> None:
        readme = Path(__file__).parent.parent / "README.md"
        text = readme.read_text(encoding="utf-8")
        section = text.split("## Inbound realtime endpoint", 1)[1]
        section = section.split("\n## ", 1)[0]
        assert "?secret=" not in section
        assert "first message" in section.lower() or "first-message" in section.lower()
