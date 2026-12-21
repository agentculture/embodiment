"""Part of the ``test_bus`` suite: broker.

Split from ``tests/test_bus.py``; helpers in ``tests/_bus_support.py``.
"""

from __future__ import annotations

import threading
import time

from embodiment.bus import (
    DEFAULT_BROKER_RETRY_INTERVAL_S,
    DEGRADED_BROKER_RECOVERED,
    DEGRADED_BROKER_UNAVAILABLE,
    DEGRADED_OVERSIZE,
    DEGRADED_PROTECTED_DROP,
    DEGRADED_SCHEMA_INVALID,
    DEGRADED_SECRET_REDACTED,
    Bus,
)
from tests._bus_support import (
    _bus_with_ok_client,
    _OkClient,
    _RaisingClient,
    _SlowClient,
    _wait_until,
)

# ── round 2, defect 2: broker fan-out must never block the publishing thread ─


class TestAsyncBrokerFanOut:
    def test_publish_returns_quickly_even_with_a_slow_broker(self):
        client = _SlowClient(delay=0.5)
        bus = Bus(client=client)
        start = time.monotonic()
        for _ in range(4):
            bus.publish("heartbeat", {})
        elapsed = time.monotonic() - start
        assert elapsed < 0.3, f"publish() blocked on the broker: {elapsed:.3f}s"
        # eventually the slow worker does deliver all 4 to the broker
        assert _wait_until(lambda: len(client.published) == 4, timeout=5.0)

    def test_close_reports_unsent_events_when_broker_is_too_slow_to_drain(self):
        """Round 3, defect 1/4: assert the REAL contract, not a tautology.

        With a 2s-per-call client and a 0.2s close deadline, the worker
        cannot possibly finish draining: worker_stopped must read False,
        unsent must be > 0, and -- the actual round-3 bug -- the client's
        publish count must NOT keep growing after close() returns (it used to:
        the worker kept draining the backlog, rebuilding a second client, for
        several more seconds after a "successful" close()).
        """
        client = _SlowClient(delay=2.0)
        bus = Bus(client=client)
        for _ in range(3):
            bus.publish("heartbeat", {})
        # Wait for a call to be genuinely IN FLIGHT (not just enqueued, and not
        # merely "a thread object exists") before closing -- otherwise close()
        # can race a worker that has not reached its first publish_event call
        # yet, and broker_worker_stopped trivially reads True for "there was
        # nothing to interrupt".
        assert _wait_until(lambda: client.calls_started >= 1, timeout=2.0)
        report = bus.close(deadline=0.2)
        assert report.elapsed_s < 1.0
        assert report.broker_worker_stopped is False
        assert report.broker_events_unsent > 0
        count_at_close = len(client.published)
        time.sleep(2.5)  # long enough for the 2s in-flight call to finish
        assert len(client.published) <= count_at_close + 1  # at most the one in-flight call
        # and, decisively, no growth AFTER that one in-flight call settles
        settled = len(client.published)
        time.sleep(0.2)
        assert len(client.published) == settled


# ── round 2, defect 3: seq assignment and in-process delivery are atomic ────


class TestOrderingUnderConcurrency:
    def _hammer_once(self, threads: int = 8, per_thread: int = 500) -> int:
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(maxsize=threads * per_thread + 10)

        def worker():
            for _ in range(per_thread):
                bus.publish("heartbeat", {})

        pool = [threading.Thread(target=worker) for _ in range(threads)]
        for t in pool:
            t.start()
        for t in pool:
            t.join(timeout=30.0)

        seqs = [e.seq for e in sub.drain()]
        inversions = sum(1 for a, b in zip(seqs, seqs[1:]) if b < a)
        assert len(seqs) == threads * per_thread
        return inversions

    def test_zero_inversions_three_runs(self):
        for run in range(3):
            assert self._hammer_once() == 0, f"run {run} saw an out-of-order delivery"


# ── round 2, defect 4: the degradation ledger is bounded ────────────────────


class TestBoundedDegradations:
    def test_fifty_thousand_invalid_publishes_do_not_grow_unbounded(self):
        bus, _client = _bus_with_ok_client()
        for _ in range(50_000):
            bus.publish("nope", {})
        assert len(bus.degradations) == 1  # one distinct code, first occurrence
        assert bus.degradation_counts[DEGRADED_SCHEMA_INVALID] == 50_000
        assert bus.degradations_dropped == 0

    def test_a_failing_hook_is_counted_not_swallowed(self):
        def bad_hook(_record):
            raise RuntimeError("boom")

        bus = Bus(client=_RaisingClient(), on_degrade=bad_hook)
        for _ in range(5):
            bus.publish("heartbeat", {})
        assert _wait_until(lambda: bus.hook_errors >= 1)

    def test_repeated_identical_code_never_hits_the_distinct_code_cap(self):
        bus, _client = _bus_with_ok_client()
        bus.publish("nope-1", {})
        bus.publish("nope-2", {})
        bus.publish(123, {})  # a third distinct "unknown kind" reason
        # all three share the SAME code (DEGRADED_SCHEMA_INVALID), so the cap
        # is on distinct CODES, not distinct reasons -- still just one entry
        assert len(bus.degradations) == 1
        assert bus.degradations_dropped == 0

    def test_distinct_code_cap_is_itself_bounded_and_counted(self, monkeypatch):
        import embodiment.bus as bus_mod

        monkeypatch.setattr(bus_mod, "_MAX_DEGRADATION_CODES", 2)
        secret = "sk-gatewaykey-marker"
        bus = Bus(client=_OkClient(), max_event_bytes=10, redact=[secret])

        bus.publish(123, {})  # distinct code #1: DEGRADED_SCHEMA_INVALID
        bus.publish(
            "state", {"component": secret, "status": "up"}
        )  # distinct code #2: SECRET_REDACTED
        bus.publish("reply", {"text": "hello"})  # distinct code #3 (OVERSIZE) -- should be DROPPED

        assert len(bus.degradations) == 2
        assert bus.degradations_dropped == 1
        assert bus.degradation_counts.get(DEGRADED_OVERSIZE, 0) == 1
        assert {d.code for d in bus.degradations} == {
            DEGRADED_SCHEMA_INVALID,
            DEGRADED_SECRET_REDACTED,
        }


# ── round 2, defect 5: subscriber drop counter must agree with what happened ─


class TestSlowSubscribers:
    def test_bounded_queue_never_grows_past_maxsize(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(kinds=["heartbeat"], maxsize=5)
        for _ in range(50):
            bus.publish("heartbeat", {})
        assert sub.qsize() <= 5

    def test_features_dropped_first_transcript_and_degradation_survive(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(include_speech=True, maxsize=4)

        bus.publish("transcript", {"role": "user", "text": "hello"})
        bus.publish("degradation", {"source": "x", "code": "y", "reason": "z"})
        bus.publish(
            "features",
            {
                "direction": "in",
                "env": "AA",
                "level_db": 0,
                "noise_floor_db": 0,
                "zero_crossing_hz": None,
            },
        )
        bus.publish(
            "features",
            {
                "direction": "in",
                "env": "BB",
                "level_db": 0,
                "noise_floor_db": 0,
                "zero_crossing_hz": None,
            },
        )
        # queue is now full (4/4): transcript, degradation, features, features.
        # Publishing 20 more features events must never evict transcript/degradation.
        for _ in range(20):
            bus.publish(
                "features",
                {
                    "direction": "in",
                    "env": "CC",
                    "level_db": 0,
                    "noise_floor_db": 0,
                    "zero_crossing_hz": None,
                },
            )

        remaining_kinds = [e.kind for e in sub.drain()]
        assert "transcript" in remaining_kinds
        assert "degradation" in remaining_kinds
        # lifetime counter (never resets, unlike the pending/gap counter) --
        # readable even after a full drain (round 2, defect 5).
        assert sub.drops > 0
        assert sub.drops_by_kind.get("features", 0) > 0
        assert sub.protected_drops == 0  # only features were ever sacrificed here

    def test_features_dropped_outright_when_queue_full_of_non_features(self):
        """When the queue is full of non-features events, an incoming features
        event is dropped outright rather than evicting a transcript/degradation
        event to make room for itself."""
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(include_speech=True, maxsize=2)
        bus.publish("transcript", {"role": "user", "text": "a"})
        bus.publish("degradation", {"source": "x", "code": "y", "reason": "z"})
        bus.publish(
            "features",
            {
                "direction": "in",
                "env": "AA",
                "level_db": 0,
                "noise_floor_db": 0,
                "zero_crossing_hz": None,
            },
        )
        kinds = [e.kind for e in sub.drain()]
        assert kinds == ["transcript", "degradation"]
        assert sub.drops == 1
        assert sub.drops_by_kind == {"features": 1}
        assert sub.protected_drops == 0

    def test_protected_drop_counter_and_gap_agree_and_bus_records_it(self):
        """Reproduces the round-1 probe scenario: 10 transcripts into a
        maxsize=4 queue with nothing else competing, so the fallback (evict
        the oldest event of ANY kind) sacrifices transcripts themselves."""
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(include_speech=True, maxsize=4)
        for i in range(10):
            bus.publish("transcript", {"role": "user", "text": f"msg {i}"})

        delivered = sub.drain()
        assert len(delivered) == 4
        assert sub.drops == 6
        assert sub.drops_by_kind == {"transcript": 6}
        assert sub.protected_drops == 6  # every one of those 6 was a "never silently" case
        assert delivered[0].gap == 6  # the counter and the gap now AGREE

        # round 2, defect 5: the bus records ONE bounded, counted degradation
        # naming that a protected kind was dropped -- never silently.
        protected_records = [d for d in bus.degradations if d.code == DEGRADED_PROTECTED_DROP]
        assert len(protected_records) == 1
        assert bus.degradation_counts[DEGRADED_PROTECTED_DROP] == 6
        assert "transcript" in protected_records[0].reason
        # never the actual spoken text
        for i in range(10):
            assert f"msg {i}" not in protected_records[0].reason

    def test_gap_field_reports_pending_drop_count_on_next_delivery(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(kinds=["heartbeat"], maxsize=1)
        for _ in range(6):
            bus.publish("heartbeat", {})
        events = sub.drain()
        assert len(events) == 1
        assert events[0].gap == 5

    def test_gap_resets_to_zero_after_being_reported_but_drops_does_not(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(kinds=["heartbeat"], maxsize=1)
        for _ in range(3):
            bus.publish("heartbeat", {})
        first = sub.get(timeout=0.0)
        assert first.gap == 2
        assert sub.drops == 2  # lifetime counter already reflects the 2 drops
        bus.publish("heartbeat", {})
        second = sub.get(timeout=0.0)
        assert second.gap == 0  # pending counter reset
        assert sub.drops == 2  # lifetime counter unaffected by the reset

    def test_slow_subscriber_does_not_slow_a_healthy_one(self):
        bus, _client = _bus_with_ok_client()
        slow = bus.subscribe(kinds=["features"], maxsize=2)  # never drained
        fast = bus.subscribe(kinds=["features"], maxsize=1000)

        for _ in range(200):
            bus.publish(
                "features",
                {
                    "direction": "in",
                    "env": "Z",
                    "level_db": 0,
                    "noise_floor_db": 0,
                    "zero_crossing_hz": None,
                },
            )

        assert slow.qsize() <= 2
        assert fast.qsize() == 200  # a healthy, draining-capable subscriber loses nothing


# ── round 2, defect 6a: a bounded retry, driven by tick(now) ────────────────


class TestBrokerRetry:
    def test_retry_interval_is_a_named_constant(self):
        assert DEFAULT_BROKER_RETRY_INTERVAL_S > 0

    def test_broker_recovers_via_tick_and_stops_retrying_once_up(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("not up yet")
            return _OkClient()

        bus = Bus(client_factory=flaky, broker_retry_interval_s=1.0)
        bus.publish("heartbeat", {})  # triggers the first (failing) attempt
        assert _wait_until(lambda: len(calls) == 1)
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)

        # ticks spaced well past the retry interval
        bus.tick(1000.0)
        bus.tick(1002.0)
        bus.tick(1010.0)
        bus.tick(1020.0)

        assert len(calls) == 2  # exactly one retry attempt, which succeeded
        assert any(d.code == DEGRADED_BROKER_RECOVERED for d in bus.degradations)

    def test_retry_is_rate_limited_not_attempted_every_tick(self):
        calls = []

        def always_fails():
            calls.append(1)
            raise OSError("still down")

        bus = Bus(client_factory=always_fails, broker_retry_interval_s=100.0)
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: len(calls) == 1)

        for i in range(20):
            bus.tick(1000.0 + i)  # 20 ticks, 1 second apart -- well under the 100s gate

        assert len(calls) <= 2  # at most one retry attempt across a sub-100s window
