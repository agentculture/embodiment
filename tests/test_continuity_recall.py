"""Part 4 of the ``tests/test_continuity.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from embodiment import continuity
from embodiment.continuity import common as continuity_common
from tests import _continuity_support
from tests._continuity_support import (
    _record,
)

clean_store_env = _continuity_support.clean_store_env


class TestRecall:
    def test_records_are_returned_in_eidetics_own_json_shape(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """The subprocess adapter returned ``eidetic recall --json`` verbatim;
        the in-process seam must hand back the same dicts, not a new shape."""
        continuity.remember(_record(id="r1", text="iceland is cold"), data_dir=tmp_path)

        outcome = continuity.recall("iceland", data_dir=tmp_path, mode="exact")

        record = outcome.records[0]
        assert set(record) >= {
            "id",
            "text",
            "type",
            "hash",
            "metadata",
            "scope",
            "score",
            "created",
            "signal",
        }
        json.dumps(outcome.records)  # must not raise

    def test_every_hit_carries_a_score_and_a_signal(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(_record(id="r1", text="iceland is cold"), data_dir=tmp_path)

        outcome = continuity.recall("iceland", data_dir=tmp_path, mode="exact")

        assert isinstance(outcome.records[0]["score"], float)
        assert isinstance(outcome.records[0]["signal"], float)

    def test_signal_is_computed_with_the_injected_clock(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """``now`` is injectable so a host's recall stays deterministic."""
        continuity.remember(
            _record(id="r1", text="iceland is cold", created="2020-01-01T00:00:00+00:00"),
            data_dir=tmp_path,
        )
        early = continuity.recall(
            "iceland",
            data_dir=tmp_path,
            mode="exact",
            now=datetime(2020, 1, 2, tzinfo=timezone.utc),
        )
        late = continuity.recall(
            "iceland",
            data_dir=tmp_path,
            mode="exact",
            now=datetime(2030, 1, 2, tzinfo=timezone.utc),
        )

        assert early.records[0]["signal"] > late.records[0]["signal"]

    def test_top_k_bounds_the_result_set(self, clean_store_env: None, tmp_path: Path) -> None:
        for index in range(5):
            continuity.remember(
                _record(id=f"r{index}", text=f"iceland entry {index}"), data_dir=tmp_path
            )

        outcome = continuity.recall("iceland", data_dir=tmp_path, mode="exact", top_k=2)

        assert len(outcome.records) == 2

    def test_shadowed_records_are_excluded_by_default(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(_record(id="live", text="iceland live"), data_dir=tmp_path)
        continuity.remember(
            _record(id="old", text="iceland old", lifecycle="shadowed"), data_dir=tmp_path
        )

        default = continuity.recall("iceland", data_dir=tmp_path, mode="exact")
        widened = continuity.recall(
            "iceland", data_dir=tmp_path, mode="exact", include_shadowed=True
        )

        assert [r["id"] for r in default.records] == ["live"]
        assert {r["id"] for r in widened.records} == {"live", "old"}

    def test_archived_records_are_excluded_by_default(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(_record(id="live", text="iceland live"), data_dir=tmp_path)
        continuity.remember(
            _record(id="gone", text="iceland gone", lifecycle="archived"), data_dir=tmp_path
        )

        default = continuity.recall("iceland", data_dir=tmp_path, mode="exact")
        widened = continuity.recall(
            "iceland", data_dir=tmp_path, mode="exact", include_archived=True
        )

        assert [r["id"] for r in default.records] == ["live"]
        assert {r["id"] for r in widened.records} == {"live", "gone"}

    def test_metadata_filters_are_passed_through(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(
            _record(id="a", text="iceland a", metadata={"family": "lesson"}), data_dir=tmp_path
        )
        continuity.remember(
            _record(id="b", text="iceland b", metadata={"family": "task"}), data_dir=tmp_path
        )

        outcome = continuity.recall(
            "iceland", data_dir=tmp_path, mode="exact", filters={"family": "lesson"}
        )

        assert [r["id"] for r in outcome.records] == ["a"]

    def test_recall_reinforces_matched_records_by_default(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """eidetic's documented recall contract: a hit bumps recall_count."""
        continuity.remember(_record(id="r1", text="iceland is cold"), data_dir=tmp_path)

        first = continuity.recall("iceland", data_dir=tmp_path, mode="exact")
        second = continuity.recall("iceland", data_dir=tmp_path, mode="exact")

        assert first.records[0]["recall_count"] == 0
        assert second.records[0]["recall_count"] == 1

    def test_reinforcement_can_be_turned_off(self, clean_store_env: None, tmp_path: Path) -> None:
        continuity.remember(_record(id="r1", text="iceland is cold"), data_dir=tmp_path)

        continuity.recall("iceland", data_dir=tmp_path, mode="exact", reinforce=False)
        second = continuity.recall("iceland", data_dir=tmp_path, mode="exact", reinforce=False)

        assert second.records[0]["recall_count"] == 0

    def test_a_failed_reinforcement_still_returns_the_records(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A read-only store must not lose the read. C3: it is still recorded."""

        class _ReadOnly:
            def search(self, *args: Any, **kwargs: Any) -> list[Any]:
                from eidetic.memory.record import Record
                from eidetic.memory.scope import Scope

                hit = Record(
                    id="r1",
                    text="iceland",
                    type="note",
                    hash="",
                    metadata={},
                    scope=Scope("default", "public"),
                )
                hit.score = 1.0
                return [hit]

            def upsert(self, record: Any) -> None:
                raise OSError("read-only file system")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _ReadOnly())

        outcome = continuity.recall("iceland", data_dir=tmp_path, mode="exact")

        assert outcome.ok is True
        assert [r["id"] for r in outcome.records] == ["r1"]
        assert outcome.degradation is not None
        assert outcome.degradation.code == continuity.CODE_REINFORCE_FAILED

    def test_import_failure_degrades_rather_than_raising(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "boom")

        outcome = continuity.recall("hi", data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_IMPORT_FAILED

    def test_a_raising_search_degrades(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Exploding:
            def search(self, *args: Any, **kwargs: Any) -> list[Any]:
                raise RuntimeError("index corrupt")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Exploding())

        outcome = continuity.recall("hi", data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.records == []
        assert outcome.degradation.code == continuity.CODE_SUBSYSTEM_ERROR
        assert outcome.degradation.exception == "RuntimeError"

    def test_a_non_record_search_result_degrades_as_malformed(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Defensive: a backend that answers with the wrong shape must not
        propagate an AttributeError into the host's main path."""

        class _Wrong:
            def search(self, *args: Any, **kwargs: Any) -> Any:
                return ["not a record"]

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Wrong())

        outcome = continuity.recall("hi", data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_MALFORMED_RESULT
