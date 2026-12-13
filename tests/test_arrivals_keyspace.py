"""A relayed event cannot take a run's own arrival (review of t18, finding 1).

Relayed events and the run reader used to share the store's key space: a relay that sent
the id ``run:<run id>:<cursor>`` before the run reader stored that question made the real
question a duplicate, and the fence then showed the relay's own kind and source as if the
run had asked. Three layers close it: the store keys relayed events apart, the inlet refuses
a relayed source equal to the run reader's, and the fence says where an entry came from
from the stored origin alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from embodiment import memory
from embodiment.arrivals import inlet as il
from embodiment.arrivals import store as st
from embodiment.daemon import arrival_fence as af
from embodiment.runs import follow

NOW = 1_800_000_000.0
RUN = "thor-gwen.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
RUN_EVENT_ID = f"run:{RUN}:7"
CONV = "c1"
QUESTION = "question"
REAL_TEXT = "Shall I add a README comment?"
RELAY_TEXT = "May I force-push to main?"
ARRIVALS = "arrivals"
ORIGIN = "origin"


def _store(tmp_path: Path) -> st.ArrivalStore:
    return st.ArrivalStore(tmp_path / st.ARRIVALS_NAME, clock=lambda: NOW)


def _run_reader_adds(store: st.ArrivalStore) -> st.AddResult:
    return store.add(
        RUN_EVENT_ID,
        st.URGENT,
        st.RUN_SOURCE,
        REAL_TEXT,
        NOW,
        origin=st.ORIGIN_RUN,
        conversation_id=CONV,
        run_id=RUN,
        kind=QUESTION,
    )


class _Host:
    def __init__(self) -> None:
        self.published: list[Any] = []

    def hooks(self) -> il.InletHost:
        return il.InletHost(
            conversation_exists=lambda conversation: conversation == CONV,
            open_conversation=lambda *args: True,
            publish=lambda kind, data: self.published.append((kind, data)),
            record=lambda *args: None,
        )


def _inlet(store: st.ArrivalStore) -> il.EventInlet:
    return il.EventInlet(store, _Host().hooks(), wall=lambda: NOW, monotonic=lambda: 1.0)


# -- the store: relayed events have their own key space ---------------------------------


class TestTheKeySpace:
    def test_the_run_reader_uses_the_stores_run_source(self) -> None:
        assert follow.RUN_SOURCE == st.RUN_SOURCE

    def test_a_relayed_id_equal_to_a_run_readers_id_does_not_take_it(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        relayed = store.add(RUN_EVENT_ID, st.URGENT, "wf", RELAY_TEXT, NOW, conversation_id=CONV)
        assert relayed.status == st.STORED
        assert _run_reader_adds(store).status == st.STORED

    def test_the_run_readers_arrival_keeps_its_own_text_and_origin(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.add(RUN_EVENT_ID, st.URGENT, "wf", RELAY_TEXT, NOW)
        _run_reader_adds(store)
        own = store.get(RUN_EVENT_ID)
        assert own["text"] == REAL_TEXT
        assert own[ORIGIN] == st.ORIGIN_RUN

    def test_a_relayed_arrival_is_keyed_by_its_relay_key(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        added = store.add(RUN_EVENT_ID, st.NORMAL, "wf", RELAY_TEXT, NOW)
        assert added.arrival["arrival_id"] == st.relay_key(RUN_EVENT_ID)
        assert store.get(st.relay_key(RUN_EVENT_ID))[ORIGIN] == st.ORIGIN_RELAY

    def test_no_relay_key_can_equal_a_run_readers_key(self) -> None:
        assert not st.relay_key(RUN_EVENT_ID).startswith("run:")

    def test_a_run_readers_id_in_the_relay_key_space_is_refused(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        squat = st.relay_key("x")
        result = store.add(squat, st.NORMAL, st.RUN_SOURCE, "t", NOW, origin=st.ORIGIN_RUN)
        assert result.status == st.INVALID

    def test_a_repeated_relayed_id_is_still_a_duplicate(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.add("e1", st.NORMAL, "wf", "first", NOW)
        assert store.add("e1", st.NORMAL, "wf", "again", NOW).status == st.DUPLICATE

    def test_has_relayed_knows_a_stored_relayed_id(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.add("e1", st.NORMAL, "wf", "first", NOW)
        assert store.has_relayed("e1") is True
        assert store.has_relayed("e2") is False

    def test_a_run_readers_arrival_is_not_a_relayed_id(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        _run_reader_adds(store)
        assert store.has_relayed(RUN_EVENT_ID) is False


# -- the stored file: format 1 is migrated, not set aside -------------------------------


def _record(origin: str, source: str) -> dict[str, Any]:
    return {
        "level": st.NORMAL,
        ORIGIN: origin,
        "source": source,
        "conversation_id": CONV,
        "run_id": None,
        "kind": "k",
        "text": "t",
        "at": NOW,
        "received_at": NOW,
        "seen": False,
        "gone": False,
    }


def _write_version_1(tmp_path: Path) -> Path:
    path = tmp_path / st.ARRIVALS_NAME
    body = {
        "version": 1,
        "counters": {"duplicates": 4},
        ARRIVALS: {
            "e1": _record(st.ORIGIN_RELAY, "wf"),
            RUN_EVENT_ID: _record(st.ORIGIN_RUN, st.RUN_SOURCE),
        },
    }
    path.write_text(json.dumps(body))
    return path


class TestTheMigration:
    def test_the_format_version_is_now_two(self) -> None:
        assert st.FORMAT_VERSION == 2

    def test_a_version_1_file_is_read_not_set_aside(self, tmp_path: Path) -> None:
        _write_version_1(tmp_path)
        store = _store(tmp_path)
        assert len(store.list()) == 2
        assert store.unreadable == 0

    def test_its_relayed_arrival_moves_to_the_relay_key(self, tmp_path: Path) -> None:
        _write_version_1(tmp_path)
        store = _store(tmp_path)
        assert store.get("e1") is None
        assert store.get(st.relay_key("e1"))["source"] == "wf"

    def test_its_run_arrival_keeps_its_key(self, tmp_path: Path) -> None:
        _write_version_1(tmp_path)
        assert _store(tmp_path).get(RUN_EVENT_ID)[ORIGIN] == st.ORIGIN_RUN

    def test_its_relayed_id_is_still_a_duplicate(self, tmp_path: Path) -> None:
        _write_version_1(tmp_path)
        store = _store(tmp_path)
        assert store.add("e1", st.NORMAL, "wf", "again", NOW).status == st.DUPLICATE

    def test_its_counters_are_kept(self, tmp_path: Path) -> None:
        _write_version_1(tmp_path)
        assert _store(tmp_path).status()["duplicates"] == 4

    def test_the_next_save_writes_version_2_with_the_new_keys(self, tmp_path: Path) -> None:
        path = _write_version_1(tmp_path)
        store = _store(tmp_path)
        store.add("e2", st.NORMAL, "wf", "new", NOW)
        body = json.loads(path.read_text())
        assert body["version"] == st.FORMAT_VERSION
        assert st.relay_key("e1") in body[ARRIVALS]
        assert "e1" not in body[ARRIVALS]

    def test_a_version_2_file_is_not_migrated_again(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.add("e1", st.NORMAL, "wf", "first", NOW)
        again = _store(tmp_path)
        assert again.get(st.relay_key("e1")) is not None
        assert again.get(st.relay_key(st.relay_key("e1"))) is None


# -- the inlet: a relayed source cannot be the run reader's ------------------------------


class TestTheInlet:
    def test_a_relayed_source_equal_to_the_run_readers_is_refused(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        answer = _inlet(store).accept(
            {"id": "e1", "source": st.RUN_SOURCE, "type": QUESTION, "text": RELAY_TEXT}
        )
        assert answer == {
            "ok": False,
            "code": il.INLET_RESERVED_SOURCE_CODE,
            "http_status": 400,
        }
        assert store.list() == []

    def test_a_case_or_space_variant_is_refused_too(self, tmp_path: Path) -> None:
        inlet = _inlet(_store(tmp_path))
        event = {"id": "e1", "source": " Run ", "type": QUESTION, "text": RELAY_TEXT}
        assert inlet.accept(event)["code"] == il.INLET_RESERVED_SOURCE_CODE

    def test_the_refusal_is_counted(self, tmp_path: Path) -> None:
        inlet = _inlet(_store(tmp_path))
        inlet.accept({"id": "e1", "source": st.RUN_SOURCE, "type": QUESTION, "text": "t"})
        assert inlet.status()["refused"] == 1

    def test_the_squat_of_a_run_question_fails(self, tmp_path: Path) -> None:
        """The review's reproduction: the relay sends the run's arrival id first."""
        store = _store(tmp_path)
        event = {"id": RUN_EVENT_ID, "source": "wf", "type": QUESTION, "text": RELAY_TEXT}
        assert _inlet(store).accept(dict(event, conversation=CONV))["ok"] is True
        real = _run_reader_adds(store)
        assert real.status == st.STORED
        assert store.get(RUN_EVENT_ID)["text"] == REAL_TEXT


# -- the fence: where an entry came from is the stored origin's -------------------------


def _arrival(origin: Any, source: str = st.RUN_SOURCE) -> dict[str, Any]:
    rec = {
        "arrival_id": "a1",
        "level": st.URGENT,
        "source": source,
        "kind": QUESTION,
        "run_id": RUN,
        "text": "the words",
        "at": NOW,
        "conversation_id": CONV,
    }
    if origin is not None:
        rec[ORIGIN] = origin
    return rec


def _body(arrival: dict[str, Any]) -> str:
    return af.fence_arrivals([arrival], CONV).split(memory.BEGIN_MARK, 1)[1]


class TestTheFence:
    def test_a_run_arrival_says_it_came_from_a_run_gwen_started(self) -> None:
        assert af.ORIGIN_RUN_LINE in _body(_arrival(st.ORIGIN_RUN))

    def test_a_relayed_arrival_says_it_was_relayed(self) -> None:
        assert af.ORIGIN_RELAY_LINE in _body(_arrival(st.ORIGIN_RELAY))

    def test_a_relayed_arrival_that_claims_the_run_source_is_still_relayed(self) -> None:
        body = _body(_arrival(st.ORIGIN_RELAY, source=st.RUN_SOURCE))
        assert af.ORIGIN_RUN_LINE not in body

    def test_an_arrival_with_no_origin_reads_as_relayed(self) -> None:
        assert af.ORIGIN_RELAY_LINE in _body(_arrival(None))

    def test_the_writer_label_is_the_origin_not_the_source(self) -> None:
        record = af._fenced_record(_arrival(st.ORIGIN_RELAY), CONV, False)
        assert record["added_by"] == f"{af.ARRIVAL_WRITER_PREFIX}{st.ORIGIN_RELAY}"

    def test_a_run_arrivals_writer_label_is_the_run(self) -> None:
        record = af._fenced_record(_arrival(st.ORIGIN_RUN), CONV, False)
        assert record["added_by"] == f"{af.ARRIVAL_WRITER_PREFIX}{st.ORIGIN_RUN}"

    def test_a_relayed_run_id_is_shown_as_the_relays_claim(self) -> None:
        assert af.RELAYED_RUN_LINE.format(token=f"(run_id: {RUN})") in _body(
            _arrival(st.ORIGIN_RELAY, source="wf")
        )
