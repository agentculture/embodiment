"""Part 3 of the ``tests/test_continuity.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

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

# ---------------------------------------------------------------------------
# eidetic seam — remember / recall behaviour
# ---------------------------------------------------------------------------


class TestRemember:
    def test_round_trip_through_the_real_library(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(
            _record(id="r1", text="the migration caused data loss", type="lesson"),
            data_dir=tmp_path,
            scope="embodiment",
        )

        outcome = continuity.recall(
            "migration", data_dir=tmp_path, scope="embodiment", mode="exact"
        )

        assert [r["id"] for r in outcome.records] == ["r1"]
        assert outcome.records[0]["type"] == "lesson"
        assert outcome.records[0]["scope"] == {"name": "embodiment", "visibility": "public"}

    def test_missing_required_keys_degrade_as_an_invalid_record(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        outcome = continuity.remember({"id": "x"}, data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_INVALID_RECORD
        assert "text" in outcome.degradation.reason
        assert "type" in outcome.degradation.reason

    def test_a_non_mapping_record_degrades_rather_than_raising(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        outcome = continuity.remember("not a mapping", data_dir=tmp_path)  # type: ignore[arg-type]

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_INVALID_RECORD

    def test_a_caller_supplied_score_is_never_stored(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """Mirrors eidetic's own rule: score is a recall-time artefact."""
        continuity.remember(_record(id="r1", score=0.99), data_dir=tmp_path)

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact")

        assert outcome.records[0]["score"] != 0.99

    def test_created_is_stamped_when_absent(self, clean_store_env: None, tmp_path: Path) -> None:
        continuity.remember(_record(id="r1"), data_dir=tmp_path)

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact")

        assert outcome.records[0]["created"] != "date-unknown"

    def test_an_explicit_created_is_preserved_verbatim(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(_record(id="r1", created="2020-01-01"), data_dir=tmp_path)

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact")

        assert outcome.records[0]["created"] == "2020-01-01"

    def test_added_by_is_passed_through_and_never_inferred(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """Identity resolution belongs to ``embodiment.identity``, one layer up.

        eidetic's CLI stamps ``added_by`` from *its own* culture.yaml; reaching
        that in-process would stamp eidetic's identity onto embodiment's records.
        """
        continuity.remember(_record(id="r1"), data_dir=tmp_path, added_by="embodiment")

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact")

        assert outcome.records[0]["added_by"] == "embodiment"

    def test_added_by_defaults_to_none_rather_than_a_guess(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(_record(id="r1"), data_dir=tmp_path)

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact")

        assert outcome.records[0]["added_by"] is None

    def test_an_inline_scope_on_the_record_is_honoured(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(
            _record(id="r1", scope={"name": "inline", "visibility": "private"}),
            data_dir=tmp_path,
        )

        outcome = continuity.recall(
            "hello", data_dir=tmp_path, scope="inline", visibility="private", mode="exact"
        )

        assert [r["id"] for r in outcome.records] == ["r1"]

    def test_a_malformed_inline_scope_degrades(self, clean_store_env: None, tmp_path: Path) -> None:
        outcome = continuity.remember(_record(id="r1", scope={"name": "inline"}), data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_INVALID_RECORD

    def test_import_failure_degrades_rather_than_raising(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "No module named 'eidetic'")

        outcome = continuity.remember(_record(), data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_IMPORT_FAILED
        assert outcome.degradation.subsystem == "eidetic"
        assert outcome.degradation.stage == "remember"

    def test_a_raising_backend_degrades_and_names_the_exception(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Exploding:
            def upsert(self, record: Any) -> None:
                raise RuntimeError("mongo is down")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Exploding())

        outcome = continuity.remember(_record(), data_dir=tmp_path)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_SUBSYSTEM_ERROR
        assert outcome.degradation.exception == "RuntimeError"
        assert "mongo is down" in outcome.degradation.reason

    def test_an_unknown_backend_degrades(self, clean_store_env: None, tmp_path: Path) -> None:
        """eidetic raises its own ``CliError`` for this; it must not reach the host."""
        outcome = continuity.remember(_record(), data_dir=tmp_path, backend="not-a-backend")

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_SUBSYSTEM_ERROR

    def test_a_runaway_reason_is_capped(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Exploding:
            def upsert(self, record: Any) -> None:
                raise RuntimeError("x" * 5000)

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Exploding())

        outcome = continuity.remember(_record(), data_dir=tmp_path)

        assert len(outcome.degradation.reason) <= continuity._MAX_REASON_LEN
