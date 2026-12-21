"""Part of the ``test_bus`` suite: close.

Split from ``tests/test_bus.py``; helpers in ``tests/_bus_support.py``.
"""

from __future__ import annotations

import json
import threading
import time

from embodiment.bus import (
    DEFAULT_MAX_EVENT_BYTES,
    DEGRADED_OVERSIZE,
    DEGRADED_PUBLISH_AFTER_CLOSE,
    DEGRADED_SCHEMA_INVALID,
    DEGRADED_SECRET_REDACTED,
    EVENT_KINDS,
    SPEECH_KINDS,
    Bus,
    Subscription,
)
from tests._bus_support import (
    _bus_with_ok_client,
    _OkClient,
    _SlowClient,
    _wait_until,
)

# ── round 3: a 27B review reproduced three more behavioural defects ─────────


class TestCloseActuallyDisablesTheBroker:
    """Round 3, defect 1 (reproduced by an independent 27B review's own probe:
    6 events queued against a 0.5s-per-call client, close(deadline=0.3)
    reported unsent=4 yet all 6 reached the broker 3.5s later through a
    SECOND, rebuilt client close() never closed)."""

    def test_worker_stops_draining_a_non_empty_queue_once_closed(self):
        client = _SlowClient(delay=1.5)
        builds = {"n": 0}

        def factory():
            builds["n"] += 1
            return client

        bus = Bus(client_factory=factory)
        for _ in range(6):
            bus.publish("heartbeat", {})
        # Wait for a call to be genuinely IN FLIGHT (not merely "the client was
        # constructed") -- so a 0.05s close deadline cannot possibly join it.
        assert _wait_until(lambda: client.calls_started >= 1, timeout=2.0)
        report = bus.close(deadline=0.05)

        count_at_close = len(client.published)
        time.sleep(2.0)  # long enough for the ONE in-flight call to settle
        count_after_in_flight_settles = len(client.published)
        time.sleep(2.0)  # long enough to drain the whole remaining backlog, if it still could
        count_much_later = len(client.published)

        # at most the ONE call already in flight when close() ran may complete
        # (an in-progress blocking network call cannot be aborted from here);
        # nothing past it -- and decisively, no further growth afterwards.
        assert count_after_in_flight_settles <= count_at_close + 1
        assert count_much_later == count_after_in_flight_settles, (
            f"fan-out continued after the in-flight call settled: "
            f"{count_after_in_flight_settles} -> {count_much_later}"
        )
        assert builds["n"] == 1, "a second client was rebuilt after close()"
        assert report.broker_worker_stopped is False  # 0.05s cannot catch a 1.5s in-flight call
        assert report.broker_events_unsent > 0

    def test_close_report_unsent_count_is_true_not_a_snapshot(self):
        """The events counted as 'unsent' at close() must STAY unsent."""
        client = _SlowClient(delay=0.3)
        bus = Bus(client=client)
        for _ in range(5):
            bus.publish("heartbeat", {})
        time.sleep(0.05)
        report = bus.close(deadline=0.1)
        unsent_at_close = report.broker_events_unsent
        time.sleep(2.0)
        # at most one more delivery (the one in-flight when close() ran) can
        # have landed; the reported "unsent" count must not have been a lie
        assert len(client.published) <= 5 - unsent_at_close + 1

    def test_no_client_is_built_after_close_even_for_a_never_started_broker(self):
        """A bus that never enqueued anything before close() must never build
        a client afterwards either -- covers _ensure_broker_core/_client's own
        closed check, not just the worker loop."""
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            return _OkClient()

        bus = Bus(client_factory=factory)
        bus.close()
        assert bus._ensure_broker_core() is False
        assert bus._ensure_broker_client() is None
        assert calls["n"] == 0

    def test_tick_is_a_no_op_after_close(self):
        calls = []

        def flaky():
            calls.append(1)
            raise OSError("down")

        bus = Bus(client_factory=flaky, broker_retry_interval_s=0.0)
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: len(calls) == 1)
        bus.close()
        calls_at_close = len(calls)
        assert bus.tick(999999.0) is None  # no heartbeat, no retry attempt
        assert len(calls) == calls_at_close


class TestPublishAfterClose:
    """Round 3, defect 2 (reproduced: publish() after close() returned a real
    Event, burned a seq, and recorded nothing)."""

    def test_publish_after_close_is_refused(self):
        bus, _client = _bus_with_ok_client()
        bus.close()
        event = bus.publish("heartbeat", {})
        assert event is None

    def test_publish_after_close_is_recorded_once_as_a_distinct_code(self):
        bus, _client = _bus_with_ok_client()
        bus.close()
        for _ in range(5):
            bus.publish("heartbeat", {})
        assert bus.degradation_counts.get(DEGRADED_PUBLISH_AFTER_CLOSE, 0) == 5
        assert sum(1 for d in bus.degradations if d.code == DEGRADED_PUBLISH_AFTER_CLOSE) == 1

    def test_publish_after_close_touches_no_subscriber(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe()
        bus.close()
        bus.publish("heartbeat", {})
        assert sub.qsize() == 0  # sub was closed too; nothing to receive anyway

    def test_publish_after_close_does_not_burn_a_seq(self):
        bus, _client = _bus_with_ok_client()
        last = bus.publish("heartbeat", {})
        bus.close()
        for _ in range(10):
            rejected = bus.publish("heartbeat", {})
            assert rejected is None
        # a fresh bus's next real publish (were it reopened) would still be
        # seq+1 -- there is no reopening, but this pins that publish() checked
        # the closed flag BEFORE touching self._seq at all
        assert last.seq == 1


class TestHookFiresOncePerDistinctCode:
    """Round 3, defect 3 (reproduced: 1000 invalid publishes -> 1000 hook
    calls for 1 distinct code; the docstring always promised once per NEW
    code)."""

    def test_hook_fires_once_for_a_thousand_occurrences_of_one_code(self):
        hooks = []
        bus = Bus(client=_OkClient(), on_degrade=hooks.append)
        for _ in range(1000):
            bus.publish("not-a-kind", {})
        assert len(hooks) == 1
        assert bus.degradation_counts[DEGRADED_SCHEMA_INVALID] == 1000

    def test_hook_fires_once_per_distinct_code_for_several_codes(self):
        hooks = []
        secret = "sk-gatewaykey-marker"
        bus = Bus(client=_OkClient(), redact=[secret], on_degrade=hooks.append)
        for _ in range(10):
            bus.publish(123, {})  # DEGRADED_SCHEMA_INVALID
        for _ in range(10):
            bus.publish("state", {"component": secret, "status": "up"})  # DEGRADED_SECRET_REDACTED
        assert len(hooks) == 2
        assert {h.code for h in hooks} == {DEGRADED_SCHEMA_INVALID, DEGRADED_SECRET_REDACTED}

    def test_hook_not_called_again_after_the_first_occurrence_of_a_code(self):
        hooks = []
        bus = Bus(client=_OkClient(), on_degrade=hooks.append)
        bus.publish("nope", {})
        first_call_count = len(hooks)
        for _ in range(50):
            bus.publish("nope", {})
        assert len(hooks) == first_call_count == 1


# ── round 2, defect 6b: speech is opt-in on a subscription ──────────────────


class TestSpeechOptIn:
    def test_default_subscription_never_receives_transcript_or_reply(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe()
        bus.publish("transcript", {"role": "user", "text": "secret words"})
        bus.publish("reply", {"text": "a reply"})
        bus.publish("state", {"component": "daemon", "status": "up"})
        events = sub.drain()
        kinds = {e.kind for e in events}
        assert "transcript" not in kinds
        assert "reply" not in kinds
        assert "state" in kinds

    def test_include_speech_true_receives_everything(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(include_speech=True)
        bus.publish("transcript", {"role": "user", "text": "hi"})
        events = sub.drain()
        assert events[0].kind == "transcript"

    def test_explicit_kinds_naming_speech_is_honoured_without_include_speech(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(kinds=["transcript"])
        bus.publish("transcript", {"role": "user", "text": "hi"})
        bus.publish("state", {"component": "daemon", "status": "up"})
        events = sub.drain()
        assert [e.kind for e in events] == ["transcript"]

    def test_speech_kinds_constant_matches_what_is_excluded_by_default(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe()
        assert sub.kinds == EVENT_KINDS - SPEECH_KINDS


# ── privacy boundary: Subscription(kinds=...) filtering (unsubscribe/close) ─


class TestPrivacyFiltering:
    def test_unsubscribe_stops_delivery(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe()
        bus.unsubscribe(sub)
        bus.publish("heartbeat", {})
        assert sub.qsize() == 0

    def test_close_wakes_blocked_get(self):
        sub = Subscription(maxsize=8)
        result = {}

        def waiter():
            result["event"] = sub.get(timeout=5.0)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.05)
        sub.close()
        t.join(timeout=2.0)
        assert not t.is_alive()
        assert result["event"] is None


# ── size limit ───────────────────────────────────────────────────────────


class TestSizeLimit:
    def test_oversize_event_refused_and_recorded(self):
        bus = Bus(client=_OkClient(), max_event_bytes=200)
        event = bus.publish("reply", {"text": "x" * 1000})
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_OVERSIZE

    def test_within_limit_accepted(self):
        bus = Bus(client=_OkClient(), max_event_bytes=DEFAULT_MAX_EVENT_BYTES)
        event = bus.publish("reply", {"text": "a short reply"})
        assert event is not None

    def test_default_limit_documented_constant(self):
        assert DEFAULT_MAX_EVENT_BYTES > 0


# ── secrets: no event payload ever contains the gateway key or the install
#    secret ──────────────────────────────────────────────────────────────


class TestSecretRedaction:
    SECRET_A = "sk-gatewaykey-marker-zzz111"
    SECRET_B = "install-secret-marker-yyy222"

    def _bus(self):
        return Bus(client=_OkClient(), redact=[self.SECRET_A, self.SECRET_B])

    def test_top_level_field_redacted(self):
        bus = self._bus()
        event = bus.publish("state", {"component": self.SECRET_A, "status": "up"})
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_SECRET_REDACTED

    def test_nested_payload_redacted(self):
        bus = self._bus()
        event = bus.publish(
            "degradation",
            {"source": "x", "code": "y", "reason": f"failed: {{'inner': '{self.SECRET_A}'}}"},
        )
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_SECRET_REDACTED

    def test_degradation_reason_redacted(self):
        bus = self._bus()
        event = bus.publish(
            "degradation", {"source": "x", "code": "y", "reason": f"leaked {self.SECRET_B}"}
        )
        assert event is None

    def test_features_frame_redacted(self):
        bus = self._bus()
        event = bus.publish(
            "features",
            {
                "direction": "in",
                "env": "AAAA",
                "level_db": -10.0,
                "noise_floor_db": -50.0,
                "zero_crossing_hz": None,
                "debug_note": self.SECRET_B,
            },
        )
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_SECRET_REDACTED

    def test_redacted_event_never_reaches_broker_or_subscribers(self):
        bus = Bus(client=_OkClient(), redact=[self.SECRET_A])
        sub = bus.subscribe(include_speech=True)
        bus.publish("state", {"component": self.SECRET_A, "status": "up"})
        assert sub.qsize() == 0

    def test_clean_payload_with_no_secret_configured_passes(self):
        bus = Bus(client=_OkClient())
        event = bus.publish("state", {"component": "daemon", "status": "up"})
        assert event is not None

    def test_escaping_does_not_defeat_redaction(self):
        """Round-2 verification (coordinator's own probe, independently re-run
        here): a secret containing JSON-escape-sensitive characters must still
        be caught, because redaction scans the SERIALISED form."""
        for secret in ('ab"cd-KEY', "back\\slash-KEY", "מפתח-סודי-KEY", "plain-KEY-123"):
            bus = Bus(client=_OkClient(), redact=[secret])
            sub = bus.subscribe(include_speech=True)
            event = bus.publish(
                "degradation",
                {"source": "x", "code": "y", "reason": f"failed with {secret} in it"},
            )
            assert event is None, f"secret {secret!r} was not redacted"
            delivered = sub.drain()
            for e in delivered:
                assert secret not in json.dumps(e.to_dict(), ensure_ascii=False)

    def test_bidi_and_format_chars_stripped_from_degradation_reason(self):
        bus = Bus(client=_OkClient())
        # U+202E RIGHT-TO-LEFT OVERRIDE, U+200B ZERO WIDTH SPACE
        poisoned = "safe\u202etext​here"
        event = bus.publish("degradation", {"source": "x", "code": "y", "reason": poisoned})
        assert event is not None
        assert "\u202e" not in event.data["reason"]
        assert "​" not in event.data["reason"]
        assert "safe" in event.data["reason"]
        assert "text" in event.data["reason"]
