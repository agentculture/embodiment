"""Part of the ``test_bus`` suite: attacks.

Split from ``tests/test_bus.py``; helpers in ``tests/_bus_support.py``.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from embodiment.bus import (
    DEGRADED_OVERSIZE,
    DEGRADED_SCHEMA_INVALID,
    LOCAL_ONLY_KINDS,
    SPEECH_KINDS,
    Bus,
    fold_degradation,
)
from embodiment.continuity import Degradation as ContinuityDegradation
from embodiment.daemon.state import DegradationRecord
from embodiment.events import EventDegradation
from embodiment.turn import TurnDegradation
from tests._bus_support import (
    FIXTURES_DIR,
    _bus_with_ok_client,
    _OkClient,
    _RaisingClient,
    _wait_until,
)

# ── fold_degradation: the one fold function, against all four real shapes ──


class TestFoldDegradation:
    def test_folds_events_event_degradation(self):
        rec = EventDegradation(code="connect-failed", reason="ConnectionRefusedError")
        folded = fold_degradation(rec, source="events")
        assert folded == {
            "source": "events",
            "code": "connect-failed",
            "reason": "ConnectionRefusedError",
        }

    def test_folds_turn_degradation(self):
        rec = TurnDegradation(code="turn-budget-exhausted", reason="max_steps reached")
        folded = fold_degradation(rec, source="turn")
        assert folded["code"] == "turn-budget-exhausted"
        assert folded["reason"] == "max_steps reached"
        assert folded["source"] == "turn"

    def test_folds_continuity_degradation(self):
        rec = ContinuityDegradation(
            subsystem="eidetic", stage="remember", code="eidetic-unavailable", reason="down"
        )
        folded = fold_degradation(rec, source="continuity")
        assert folded == {"source": "continuity", "code": "eidetic-unavailable", "reason": "down"}

    def test_folds_daemon_state_degradation_record(self):
        rec = DegradationRecord(
            ts=0.0, code="state-dir-fallback", detail="used /tmp fallback", id="x"
        )
        folded = fold_degradation(rec, source="daemon")
        assert folded == {
            "source": "daemon",
            "code": "state-dir-fallback",
            "reason": "used /tmp fallback",
        }

    def test_fold_result_publishes_as_a_valid_degradation_event(self):
        bus, _client = _bus_with_ok_client()
        rec = TurnDegradation(code="turn-budget-exhausted", reason="max_steps reached")
        event = bus.publish("degradation", fold_degradation(rec, source="turn"))
        assert event is not None

    def test_fold_sanitises_bidi_in_reason(self):
        rec = TurnDegradation(code="x", reason="a\u202eb")
        folded = fold_degradation(rec, source="turn")
        assert "\u202e" not in folded["reason"]

    def test_fold_never_raises_on_missing_attributes(self):
        class _Empty:
            pass

        folded = fold_degradation(_Empty(), source="mystery")
        assert folded["code"] == "unknown"
        assert folded["reason"] == ""
        assert folded["source"] == "mystery"

    def test_fold_source_restricted_to_safe_charset(self):
        folded = fold_degradation(
            TurnDegradation(code="c", reason="r"), source="bad/../source\x00!"
        )
        assert all(ch.isalnum() or ch in "._-" for ch in folded["source"])


# ── attacks: fed the way an attacker or a hostile daemon feeds it ─────────


class TestAttacks:
    def test_nul_bytes_in_text_do_not_crash(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("reply", {"text": "hello\x00world"})
        assert event is not None  # accepted, JSON handles NUL fine

    def test_10k_character_string(self):
        bus = Bus(client=_OkClient(), max_event_bytes=1_000_000)
        event = bus.publish("reply", {"text": "x" * 10_000})
        assert event is not None
        assert bus.degradations == []

    def test_10k_character_string_over_default_limit_is_refused_not_raised(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("reply", {"text": "x" * 10_000})
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_OVERSIZE

    def test_unicode_bidi_line_separators_in_text(self):
        bus, _client = _bus_with_ok_client()
        poisoned = "line1 line2\u0085line3\u202e"
        event = bus.publish("reply", {"text": poisoned})
        assert event is not None  # reply text is speech; not sanitised, only degradation is

    def test_path_separators_and_dotdot_in_token_fields(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("state", {"component": "../../etc/passwd", "status": "up"})
        assert event is not None  # not a filesystem path in this module; accepted as data

    def test_non_dict_data_does_not_crash(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("state", "not a dict")  # type: ignore[arg-type]
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_SCHEMA_INVALID

    def test_none_data_does_not_crash(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("heartbeat", None)
        assert event is not None  # heartbeat has no required fields

    def test_non_json_serialisable_data_degrades_not_raises(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("reply", {"text": "ok", "blob": object()})
        assert event is None
        assert bus.degradations[-1].code == DEGRADED_SCHEMA_INVALID

    def test_ten_thousand_repeated_publishes(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(maxsize=50)
        for _ in range(10_000):
            bus.publish("heartbeat", {})
        assert sub.qsize() <= 50
        assert sub.drops > 0

    def test_hanging_dependency_client_does_not_block_publish(self):
        """A client_factory that raises repeatedly must not slow subsequent publishes.

        Round 2: the factory now runs on the broker worker thread, not the
        caller's, so this bounds publish() itself rather than the factory call.
        """
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            raise TimeoutError("simulated hang-then-fail")

        bus = Bus(client_factory=factory)
        start = time.monotonic()
        for _ in range(20):
            bus.publish("heartbeat", {})
        elapsed = time.monotonic() - start
        assert elapsed < 1.0
        assert _wait_until(lambda: calls["n"] == 1)
        # constructor is only ever attempted once per disable-cycle
        time.sleep(0.05)
        assert calls["n"] == 1

    def test_close_is_idempotent_and_never_raises(self):
        bus = Bus(client=_RaisingClient())
        bus.publish("heartbeat", {})  # forces broker client construction attempt
        report1 = bus.close()
        report2 = bus.close()
        assert report1.subscribers_closed >= 0
        assert report2.subscribers_closed == 0  # nothing left the second time
        assert report2.broker_worker_stopped is True

    def test_close_reports_elapsed_within_deadline(self):
        bus, _client = _bus_with_ok_client()
        bus.subscribe()
        report = bus.close(deadline=2.0)
        assert report.elapsed_s < 2.0

    def test_publish_from_many_threads_does_not_corrupt_sequence(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(maxsize=10_000)
        errors = []

        def worker():
            try:
                for _ in range(200):
                    bus.publish("heartbeat", {})
            except Exception as exc:  # pragma: no cover - would be the defect
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert errors == []
        events = sub.drain()
        seqs = [e.seq for e in events]
        assert len(seqs) == len(set(seqs)), "duplicate sequence numbers under concurrency"

    def test_unicode_format_chars_survive_general_attack_scan(self):
        """Plant a marker with a bidi char in a degradation reason and confirm
        the marker text survives while the bidi char itself is stripped."""
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe()
        marker = "MARKER_9f3a"
        bus.publish("degradation", {"source": "x", "code": "y", "reason": f"{marker}​"})
        delivered = sub.drain()[0]
        assert marker in delivered.data["reason"]
        assert "​" not in delivered.data["reason"]

    def test_reentrant_publish_from_on_degrade_hook_does_not_deadlock(self):
        """A hostile/careless host publishing FROM inside its own on_degrade
        callback must not deadlock the bus (self._lock is released before the
        hook runs; self._degrade's own lock use is not held across it)."""
        calls = []

        def hook(record):
            calls.append(record)
            bus.publish("degradation", {"source": "x", "code": record.code, "reason": "handled"})

        bus = Bus(
            client=_RaisingClient(), on_degrade=hook
        )  # broker-unavailable fires deterministically
        sub = bus.subscribe(include_speech=True)
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: len(calls) >= 1, timeout=1.0)
        assert _wait_until(lambda: sub.qsize() >= 1, timeout=1.0)


# ── measured cost: 60 features/sec to 3 in-process subscribers, 10 sim
#    seconds. Reported in the task's final report, not asserted as a strict
#    pass/fail beyond a loose sanity bound. ──────────────────────────────────


def test_measured_cost_60hz_features_3_subscribers_10s(capsys):
    bus, _client = _bus_with_ok_client()
    subs = [bus.subscribe(kinds=["features"], maxsize=2000) for _ in range(3)]

    payload = {
        "direction": "in",
        "env": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "level_db": -20.0,
        "noise_floor_db": -55.0,
        "zero_crossing_hz": 180.0,
    }

    total_events = 60 * 10  # 60/s for 10 simulated seconds
    peak_depth = 0
    start = time.monotonic()
    for _ in range(total_events):
        bus.publish("features", payload)
        for sub in subs:
            depth = sub.qsize()
            if depth > peak_depth:
                peak_depth = depth
    elapsed = time.monotonic() - start

    for sub in subs:
        assert sub.qsize() == total_events  # never dropped (never above bounded maxsize)

    print(
        f"\nMEASURED: {total_events} features events to {len(subs)} subscribers "
        f"in {elapsed:.4f}s ({total_events / elapsed:.0f} events/s), "
        f"peak per-subscriber queue depth observed: {peak_depth}"
    )
    # Loose sanity bound only: this is a simulated-time test (no real sleeping),
    # so 600 in-process publishes must not take anywhere near a full second.
    assert elapsed < 2.0


# ── envelope ids never repeat across runs (found live, 2026-10-24, d7) ───────


def test_envelope_ids_differ_between_two_runs_of_the_same_source():
    """seq restarts at 1 every run; culture-rules drops a repeated id as a duplicate."""
    ids = []
    for _ in range(2):
        bus, client = _bus_with_ok_client()
        try:
            bus.publish("heartbeat", {})
            assert _wait_until(lambda: client.published), "nothing reached the broker client"
        finally:
            bus.close(deadline=1.0)
        ids.append(client.published[0][0].id)
    assert ids[0] != ids[1]
    assert all(i.startswith("evt-bus-") for i in ids)


# ── what stays in-process (deviation d8) ─────────────────────────────────────


@pytest.mark.parametrize("kind", sorted(LOCAL_ONLY_KINDS))
def test_local_only_kinds_reach_subscribers_but_never_the_broker(kind):
    fixture = json.loads((FIXTURES_DIR / f"{kind}.json").read_text())
    bus, client = _bus_with_ok_client()
    sub = bus.subscribe(kinds={kind})
    try:
        assert bus.publish(kind, fixture["data"]) is not None
        bus.publish("heartbeat", {})  # a broker-bound kind after it, to wait on
        assert _wait_until(lambda: client.published)
        assert [e.type for e, _ in client.published] == ["embodiment.bus.heartbeat"]
        assert [e.kind for e in sub.drain()] == [kind]
    finally:
        bus.close(deadline=1.0)


def test_gwens_own_events_are_local_only():
    """d8 keeps ``conversation`` in-process, D5 adds ``run`` and ``arrival``, issue 90
    ``silence``; the other speech and features still reach the broker."""
    assert LOCAL_ONLY_KINDS == {"conversation", "run", "arrival", "silence"}


def test_silence_is_a_speech_kind_and_local_only():
    assert "silence" in SPEECH_KINDS
    assert "silence" in LOCAL_ONLY_KINDS


@pytest.mark.parametrize("kind", ["run", "arrival"])
def test_run_and_arrival_publish_forwards_nothing_to_the_broker_client(kind):
    """h57: a run event and an arrival reach subscribers and never the broker client."""
    bus, client = _bus_with_ok_client()
    sub = bus.subscribe(kinds={kind})
    try:
        assert kind in LOCAL_ONLY_KINDS
        data = json.loads((FIXTURES_DIR / f"{kind}.json").read_text())["data"]
        assert bus.publish(kind, data) is not None
        bus.close(deadline=1.0)
        assert client.published == []
        assert [e.kind for e in sub.drain()] == [kind]
    finally:
        bus.close(deadline=1.0)


@pytest.mark.parametrize("kind", ["run", "arrival"])
def test_run_and_arrival_with_a_missing_field_are_refused(kind):
    """o7: a publish missing a required field is refused and recorded, never delivered."""
    bus, client = _bus_with_ok_client()
    sub = bus.subscribe(kinds={kind})
    try:
        data = json.loads((FIXTURES_DIR / f"{kind}.json").read_text())["data"]
        del data["at"]
        assert bus.publish(kind, data) is None
        assert sub.qsize() == 0
        assert client.published == []
    finally:
        bus.close(deadline=1.0)
