"""Tests for embodiment.bus (plan task t13, spec target h16).

Structured by acceptance criterion, then by the round-2 defect an independent
probe found (see embodiment/bus/__init__.py's module docstring, "Round 2" section),
plus an attack section and a measured-cost section the task brief asked to be
reported (not a pass/fail assertion, though a loose sanity bound is asserted
so a real regression still fails the suite)."""

from __future__ import annotations

import pytest

from embodiment.bus import (
    DEGRADED_BROKER_UNAVAILABLE,
    DEGRADED_SCHEMA_INVALID,
    EVENT_KINDS,
    HEARTBEAT_INTERVAL_S,
    SCHEMA_VERSION,
    Bus,
)
from tests._bus_support import (
    _ARRIVAL,
    _bus_with_ok_client,
    _FailingResultClient,
    _load_fixture,
    _load_schema,
    _RaisingClient,
    _wait_until,
)

# ── criterion 1: every event validates against the committed schema fixtures,
#    and carries a schema version ──────────────────────────────────────────


class TestSchemaValidation:
    def test_all_nine_kinds_have_fixtures(self):
        schema = _load_schema()
        assert set(schema["kinds"]) == EVENT_KINDS

    @pytest.mark.parametrize("kind", sorted(EVENT_KINDS))
    def test_fixture_matches_required_fields(self, kind):
        schema = _load_schema()
        fixture = _load_fixture(kind)
        assert fixture["kind"] == kind
        assert fixture["v"] == SCHEMA_VERSION
        for field_name in ("v", "kind", "ts", "seq", "source", "data"):
            assert field_name in fixture
        for required in schema["kinds"][kind]["required"]:
            assert required in fixture["data"], f"{kind} fixture missing required '{required}'"

    @pytest.mark.parametrize("kind", sorted(EVENT_KINDS))
    def test_schema_required_fields_exactly_match_the_bus_own_contract(self, kind):
        """Round 3, defect 5: the fixture contract was pinned one way only
        (schema.json's required set is a SUBSET of the fixture, and the
        fixture is a subset of it) -- nothing forced schema.json and
        embodiment.bus._REQUIRED_DATA_FIELDS to actually AGREE with each
        other. A schema.json edit that drifted from the real validator could
        pass every other test here. Assert equality, not just subset."""
        import embodiment.bus as bus_mod

        schema = _load_schema()
        assert set(schema["kinds"][kind]["required"]) == set(bus_mod._REQUIRED_DATA_FIELDS[kind])

    def test_schema_and_bus_agree_on_the_full_kind_set(self):
        import embodiment.bus as bus_mod

        schema = _load_schema()
        assert set(schema["kinds"]) == set(bus_mod._REQUIRED_DATA_FIELDS) == EVENT_KINDS

    @pytest.mark.parametrize("kind", sorted(EVENT_KINDS))
    def test_bus_publish_of_fixture_data_succeeds(self, kind):
        """Publishing the exact fixture's data payload through Bus.publish succeeds."""
        bus, _client = _bus_with_ok_client()
        fixture = _load_fixture(kind)
        event = bus.publish(kind, fixture["data"])
        assert event is not None, bus.degradations
        assert event.v == SCHEMA_VERSION
        assert event.kind == kind

    def test_publish_carries_schema_version(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("heartbeat", {})
        assert event.v == 1
        assert event.to_dict()["v"] == 1

    @pytest.mark.parametrize(
        "kind,bad_data",
        [
            ("state", {"component": "daemon"}),  # missing status
            ("mic", {"hot": "yes", "ear": "local"}),  # hot not bool
            ("turn", {"phase": "started"}),  # missing step_count
            ("transcript", {"role": "narrator", "text": "x"}),  # bad role
            ("transcript", {"role": "user"}),  # missing text
            ("reply", {}),  # missing text
            ("degradation", {"source": "x", "code": "", "reason": "y"}),  # empty code
            (
                "features",
                {
                    "direction": "sideways",
                    "env": "",
                    "level_db": 0,
                    "noise_floor_db": 0,
                    "zero_crossing_hz": None,
                },
            ),
            ("clients", {"count": "two", "remote": 0}),  # count not int
            ("run", {"run_id": "r1", "state": "done"}),  # missing at
            ("run", {"run_id": "r1", "state": "paused", "at": 1.0}),  # not a run state
            ("arrival", {"id": "a1", "level": "normal", "source": "run", "at": 1.0}),
            (
                "arrival",
                {
                    "id": "a1",
                    "level": "loud",
                    "source": "run",
                    "conversation_id": "c",
                    "seen": False,
                    "at": 1.0,
                },
            ),  # not a level
        ],
    )
    def test_invalid_payload_refused_and_recorded(self, kind, bad_data):
        bus, _client = _bus_with_ok_client()
        event = bus.publish(kind, bad_data)
        assert event is None
        assert len(bus.degradations) == 1
        assert bus.degradations[0].code == DEGRADED_SCHEMA_INVALID
        assert kind in bus.degradations[0].reason

    def test_unknown_kind_refused_and_recorded(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("not-a-real-kind", {})
        assert event is None
        assert bus.degradations[0].code == DEGRADED_SCHEMA_INVALID

    def test_refused_event_never_reaches_broker_or_subscribers(self):
        bus, client = _bus_with_ok_client()
        sub = bus.subscribe(include_speech=True)
        bus.publish("mic", {"hot": "not-a-bool", "ear": "local"})
        assert client.published == []
        assert sub.qsize() == 0

    @pytest.mark.parametrize(
        "kind,data,expected",
        [
            ("state", "not-a-dict", "data"),
            ("state", {"component": "daemon"}, "status"),
            ("transcript", {"role": "narrator", "text": "x"}, "role"),
            ("transcript", {"role": "user", "text": 5}, "text"),
            ("reply", {"text": None}, "text"),
            ("mic", {"hot": 1, "ear": "local"}, "hot"),
            ("degradation", {"source": "x", "code": 7, "reason": "y"}, "code"),
            ("degradation", {"source": "x", "code": "", "reason": "y"}, "code"),
            ("degradation", {"source": "x", "code": "c", "reason": None}, "reason"),
            ("degradation", {"source": "", "code": "c", "reason": "y"}, "source"),
            ("degradation", {"source": 3, "code": "c", "reason": "y"}, "source"),
            (
                "features",
                {
                    "direction": "up",
                    "env": "",
                    "level_db": 0,
                    "noise_floor_db": 0,
                    "zero_crossing_hz": 0,
                },
                "direction",
            ),
            ("clients", {"count": True, "remote": 0}, "count"),  # bool is not a count
            ("clients", {"count": "2", "remote": 0}, "count"),
            ("clients", {"count": 2, "remote": 0}, None),
            ("degradation", {"source": "x", "code": "c", "reason": "y"}, None),
            ("heartbeat", {}, None),
            ("run", {"run_id": "r1", "state": "done", "at": 1.0}, None),
            ("run", {"run_id": "", "state": "done", "at": 1.0}, "run_id"),
            ("run", {"run_id": "r1", "state": "paused", "at": 1.0}, "state"),
            ("arrival", {**_ARRIVAL, "id": ""}, "id"),
            ("arrival", {**_ARRIVAL, "level": "loud"}, "level"),
            ("arrival", {**_ARRIVAL, "seen": 0}, "seen"),
            ("arrival", _ARRIVAL, None),
        ],
    )
    def test_validate_data_names_the_first_bad_field(self, kind, data, expected):
        """Pins the field name each per-kind type check reports, including the
        branches the publish-level tests never reach (a non-string transcript
        text, a non-string degradation reason, an empty source, a bool count).
        """
        from embodiment.bus import _validate_data

        assert _validate_data(kind, data) == expected


# ── criterion 2: heartbeat at a fixed interval; missing broker degrades
#    visibly to in-process ──────────────────────────────────────────────────


class TestHeartbeat:
    def test_interval_is_a_named_constant(self):
        assert HEARTBEAT_INTERVAL_S > 0

    def test_tick_emits_at_fixed_interval_only(self):
        bus, _client = _bus_with_ok_client()
        sub = bus.subscribe(kinds=["heartbeat"])

        t0 = 1000.0
        assert bus.tick(t0) is not None  # first tick always establishes baseline
        assert bus.tick(t0 + 1.0) is None  # well under the interval
        assert bus.tick(t0 + HEARTBEAT_INTERVAL_S - 0.01) is None  # just under
        ev = bus.tick(t0 + HEARTBEAT_INTERVAL_S)  # exactly at the interval
        assert ev is not None
        assert ev.kind == "heartbeat"

        events = sub.drain()
        assert len(events) == 2
        assert all(e.kind == "heartbeat" for e in events)

    def test_tick_never_reads_a_wall_clock(self):
        """Two identical (now) sequences produce identical emit/no-emit decisions."""
        bus_a, _ = _bus_with_ok_client()
        bus_b, _ = _bus_with_ok_client()
        sequence = [
            0.0,
            5.0,
            HEARTBEAT_INTERVAL_S,
            HEARTBEAT_INTERVAL_S + 2,
            HEARTBEAT_INTERVAL_S * 3,
        ]
        results_a = [bus_a.tick(t) is not None for t in sequence]
        results_b = [bus_b.tick(t) is not None for t in sequence]
        assert results_a == results_b


class TestBrokerDegradation:
    def test_missing_broker_import_degrades_in_process_continues(self, monkeypatch):
        import embodiment.bus as bus_mod

        def _boom():
            raise ImportError("no events_cli installed")

        monkeypatch.setattr(bus_mod, "_load_envelope_core", _boom)
        bus = Bus()
        sub = bus.subscribe(include_speech=True)

        for _ in range(5):
            bus.publish("heartbeat", {})

        assert _wait_until(lambda: sub.qsize() == 5)
        # bounded ledger: one distinct code, count >= 1 (>=1 worker attempts)
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        assert any(d.code == DEGRADED_BROKER_UNAVAILABLE for d in bus.degradations)
        assert sum(1 for d in bus.degradations if d.code == DEGRADED_BROKER_UNAVAILABLE) == 1

    def test_raising_client_degrades_once_not_per_event(self):
        bus = Bus(client=_RaisingClient())
        sub = bus.subscribe(include_speech=True)
        for _ in range(10):
            bus.publish("heartbeat", {})
        assert _wait_until(lambda: sub.qsize() == 10)
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        assert sum(1 for d in bus.degradations if d.code == DEGRADED_BROKER_UNAVAILABLE) == 1

    def test_publish_result_ok_false_degrades(self):
        bus = Bus(client=_FailingResultClient())
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)

    def test_healthy_broker_receives_every_event(self):
        bus, client = _bus_with_ok_client()
        for _ in range(4):
            bus.publish("heartbeat", {})
        assert _wait_until(lambda: len(client.published) == 4)
        assert bus.degradations == []

    def test_on_degrade_callback_invoked(self):
        seen = []
        bus = Bus(client=_RaisingClient(), on_degrade=seen.append)
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: len(seen) == 1)
        assert seen[0].code == DEGRADED_BROKER_UNAVAILABLE


# ── round 2, defect 1: speech (and other caller data) must never leak into a
#    degradation reason via str(exc)/repr(exc)/result.reason ─────────────────


class TestExceptionTextNeverLeaked:
    MARK = "MARK-SPEECH-do-not-leak-9f3a"

    def test_exception_message_echoing_payload_never_reaches_a_degradation(self):
        class EchoClient:
            def publish_event(self, envelope, topic, **kwargs):
                raise RuntimeError(f"broker refused body={envelope.data}")

            def close(self):
                pass

        bus = Bus(client=EchoClient())
        # A broker-bound kind (speech never reaches the broker since 2026-10-24).
        bus.publish("turn", {"phase": self.MARK, "step_count": 0})
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        for d in bus.degradations:
            assert self.MARK not in d.reason

    def test_publish_result_reason_is_restricted_not_trusted_verbatim(self):
        """A broker's PublishResult.reason is untrusted, transport-controlled
        text: it is surfaced ONLY when it is already a clean safe token (a
        real broker's reason is a short slug like "no_conn"); anything that
        required alteration to become safe is dropped WHOLESALE to a fixed
        generic string, never partially kept (round 2, defect 1)."""
        poisoned = f'inject "{self.MARK}" \u202e and spaces'
        bus = Bus(client=_FailingResultClient(reason=poisoned))
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        record = next(d for d in bus.degradations if d.code == DEGRADED_BROKER_UNAVAILABLE)
        assert self.MARK not in record.reason
        assert '"' not in record.reason
        assert "\u202e" not in record.reason

    def test_clean_transport_reason_slug_survives_unaltered(self):
        """A real broker's reason ("no_conn", a paho rc slug) is exactly the
        shape _reason_or_generic is designed to pass through."""
        bus = Bus(client=_FailingResultClient(reason="no_conn"))
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        record = next(d for d in bus.degradations if d.code == DEGRADED_BROKER_UNAVAILABLE)
        assert "no_conn" in record.reason

    def test_ensure_client_construction_failure_never_leaks_its_message(self):
        def factory():
            raise RuntimeError(f"cannot connect: last transcript was {self.MARK!r}")

        bus = Bus(client_factory=factory)
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        for d in bus.degradations:
            assert self.MARK not in d.reason
            assert "transcript" not in d.reason
        # round 4: embodiment.safe_reason.describe_exception -- class name,
        # message length and a fingerprint, never the message itself.
        assert any(d.reason.startswith("RuntimeError (message:") for d in bus.degradations)
        assert any("fp:" in d.reason for d in bus.degradations)

    def test_json_not_serialisable_error_never_leaks_object_repr(self):
        bus, _client = _bus_with_ok_client()
        event = bus.publish("reply", {"text": "ok", "blob": object()})
        assert event is None
        reason = bus.degradations[-1].reason
        assert "object" not in reason.lower() or "TypeError" in reason
        # class name only, never the default TypeError message text which
        # names the unserialisable type's repr
        assert "0x" not in reason

    def test_errno_name_used_for_oserror_never_strerror_text(self):
        def factory():
            raise ConnectionRefusedError()

        bus = Bus(client_factory=factory)
        bus.publish("heartbeat", {})
        assert _wait_until(lambda: bus.degradation_counts.get(DEGRADED_BROKER_UNAVAILABLE, 0) >= 1)
        record = next(d for d in bus.degradations if d.code == DEGRADED_BROKER_UNAVAILABLE)
        assert "ConnectionRefusedError" in record.reason
        assert "Connection refused" not in record.reason  # strerror text, never included
