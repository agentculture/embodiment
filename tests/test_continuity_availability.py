"""Part 5 of the ``tests/test_continuity.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from embodiment import continuity
from embodiment.continuity import assessment as continuity_assessment
from embodiment.continuity import common as continuity_common
from tests import _continuity_support
from tests._continuity_support import (
    _artifact,
    _fake_embed,
    _record,
)

clean_store_env = _continuity_support.clean_store_env


def _dead_embed(texts: list[str]) -> list[list[float]]:
    """An embedder that is down — drives coherence's real ``unavailable`` path."""
    from coherence.meaning import EmbedUnavailable

    raise EmbedUnavailable("embedding endpoint unreachable at http://127.0.0.1:1/v1")


# ---------------------------------------------------------------------------
# TRAP #2 — partial availability rides the payload, not the return
# ---------------------------------------------------------------------------


class TestTrapTwoPartialAvailability:
    """Over the CLI this was "exit 0 with an ``unavailable`` map". In-process it
    is "returned normally with an ``unavailable`` map" — the same trap wearing
    different clothes. Never infer success from "it didn't raise"."""

    def test_unreachable_embedder_records_degradation_despite_a_clean_return(
        self, tmp_path: Path
    ) -> None:
        """THE central acceptance criterion, ported from the subprocess suite
        and now run against the REAL coherence engine."""
        artifact = _artifact(tmp_path)

        outcome = continuity.assess(artifact, embed_fn=_dead_embed)

        # coherence returned normally and produced a usable, partial report...
        assert outcome.ok is True
        assert outcome.unavailable
        assert "meaning" in outcome.unavailable
        assert "investiture" in outcome.unavailable
        assert "quality" in outcome.domains
        # ...but reading ok alone would hide the gap. It must be recorded.
        assert outcome.degradation is not None
        assert outcome.degradation.subsystem == "coherence"
        assert outcome.degradation.stage == "assess"
        assert outcome.degradation.code == continuity.CODE_DOMAIN_UNAVAILABLE
        assert "meaning" in outcome.degradation.reason
        assert "investiture" in outcome.degradation.reason

    def test_a_clean_return_is_not_treated_as_a_clean_run(self, tmp_path: Path) -> None:
        """The regression this whole class exists to prevent, stated bluntly."""
        artifact = _artifact(tmp_path)

        outcome = continuity.assess(artifact, embed_fn=_dead_embed)

        assert outcome.ok is True
        assert outcome.degradation is not None

    def test_full_availability_records_no_degradation(self, tmp_path: Path) -> None:
        artifact = _artifact(tmp_path)

        outcome = continuity.assess(artifact, embed_fn=_fake_embed)

        assert outcome.ok is True
        assert outcome.unavailable == {}
        assert outcome.degradation is None
        assert set(outcome.domains) == {"quality", "meaning", "investiture"}

    def test_the_unavailable_map_is_surfaced_verbatim(self, tmp_path: Path) -> None:
        """A host needs the machine-readable code, not just the human reason."""
        artifact = _artifact(tmp_path)

        outcome = continuity.assess(artifact, embed_fn=_dead_embed)

        assert outcome.unavailable["meaning"]["code"] == "embed_endpoint_unreachable"

    def test_a_synthetic_partial_payload_still_degrades(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Pinned independently of coherence's own internals, so the guard
        survives a change in *which* domains can go unavailable."""
        payload = {
            "domain": "assess",
            "score_type": "multi_domain_report",
            "scores": {},
            "frame": None,
            "diagnostics": [{"code": "domain_unavailable", "message": "signal unavailable"}],
            "artifact": "x",
            "domains": {"quality": {}},
            "unavailable": {"signal": {"code": "whatever", "reason": "nope"}},
        }
        monkeypatch.setattr(continuity_assessment, "_coherence_assess", lambda *a, **k: payload)

        outcome = continuity.assess(_artifact(tmp_path))

        assert outcome.ok is True
        assert outcome.degradation.code == continuity.CODE_DOMAIN_UNAVAILABLE
        assert "signal" in outcome.degradation.reason


class TestAssess:
    def test_a_missing_artifact_degrades_rather_than_raising(self, tmp_path: Path) -> None:
        """coherence's library layer lets file I/O errors propagate — the CLI
        boundary converted them to exit 1/2. In-process embodiment IS that
        boundary, so it must catch them."""
        outcome = continuity.assess(tmp_path / "nope.md", embed_fn=_fake_embed)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_ARTIFACT_UNREADABLE
        assert outcome.degradation.exception == "FileNotFoundError"

    def test_a_directory_artifact_degrades(self, tmp_path: Path) -> None:
        outcome = continuity.assess(tmp_path, embed_fn=_fake_embed)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_ARTIFACT_UNREADABLE

    def test_undecodable_bytes_degrade(self, tmp_path: Path) -> None:
        artifact = tmp_path / "artifact.md"
        artifact.write_bytes(b"\xff\xfe\x00binary")

        outcome = continuity.assess(artifact, embed_fn=_fake_embed)

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_ARTIFACT_UNREADABLE

    def test_import_failure_degrades_rather_than_raising(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_COHERENCE_IMPORT_ERROR", "No module named 'numpy'")

        outcome = continuity.assess(_artifact(tmp_path))

        assert outcome.ok is False
        assert outcome.domains == {}
        assert outcome.unavailable == {}
        assert outcome.degradation.code == continuity.CODE_IMPORT_FAILED
        assert outcome.degradation.subsystem == "coherence"
        assert "numpy" in outcome.degradation.reason

    def test_an_unexpected_engine_error_degrades(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise ValueError("anchor set is corrupt")

        monkeypatch.setattr(continuity_assessment, "_coherence_assess", _boom)

        outcome = continuity.assess(_artifact(tmp_path))

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_SUBSYSTEM_ERROR
        assert outcome.degradation.exception == "ValueError"

    def test_a_non_dict_report_degrades_as_malformed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            continuity_assessment, "_coherence_assess", lambda *a, **k: ["not", "a", "dict"]
        )

        outcome = continuity.assess(_artifact(tmp_path))

        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_MALFORMED_RESULT

    def test_reference_date_defaults_to_today_like_the_cli(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """coherence's engine never reads the clock; its CLI supplies today.
        In-process embodiment is the boundary, so it supplies today too."""
        seen: dict[str, Any] = {}

        def _capture(path: Any, **kwargs: Any) -> dict[str, Any]:
            seen.update(kwargs)
            return {"domains": {}, "unavailable": {}}

        monkeypatch.setattr(continuity_assessment, "_coherence_assess", _capture)

        continuity.assess(_artifact(tmp_path))

        assert seen["reference_date"] == date.today()

    def test_an_explicit_reference_date_wins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        def _capture(path: Any, **kwargs: Any) -> dict[str, Any]:
            seen.update(kwargs)
            return {"domains": {}, "unavailable": {}}

        monkeypatch.setattr(continuity_assessment, "_coherence_assess", _capture)

        continuity.assess(_artifact(tmp_path), reference_date=date(2020, 1, 1))

        assert seen["reference_date"] == date(2020, 1, 1)

    def test_assess_needs_no_storage_anchor(self, clean_store_env: None, tmp_path: Path) -> None:
        """coherence reads a path and talks to an embedder; it has no
        cwd-dependent store to land in, so trap #1 does not apply."""
        outcome = continuity.assess(_artifact(tmp_path), embed_fn=_fake_embed)

        assert outcome.ok is True
        assert "EIDETIC_DATA_DIR" not in os.environ


# ---------------------------------------------------------------------------
# never raise into the host
# ---------------------------------------------------------------------------


class TestNeverRaises:
    """Every entry point returns a value plus a recorded transition — always."""

    def test_no_entry_point_raises_when_both_subsystems_are_gone(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "gone")
        monkeypatch.setattr(continuity_common, "_COHERENCE_IMPORT_ERROR", "gone")

        assert continuity.probe().mode == continuity.NO_CONTINUITY
        assert continuity.remember(_record(), data_dir=tmp_path).ok is False
        assert continuity.recall("hi", data_dir=tmp_path).ok is False
        assert continuity.assess(_artifact(tmp_path)).ok is False

    def test_every_failure_carries_a_recorded_degradation(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """C3: nothing degrades silently — a False ``ok`` always has a reason."""
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "gone")
        monkeypatch.setattr(continuity_common, "_COHERENCE_IMPORT_ERROR", "gone")

        for outcome in (
            continuity.remember(_record(), data_dir=tmp_path),
            continuity.recall("hi", data_dir=tmp_path),
            continuity.assess(_artifact(tmp_path)),
        ):
            assert outcome.ok is False
            assert outcome.degradation is not None
            assert outcome.degradation.reason

    def test_a_base_exception_from_a_subsystem_is_not_swallowed(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``KeyboardInterrupt``/``SystemExit`` must still reach the host —
        "never raise" means never raise *errors*, not never yield control."""

        class _Interrupting:
            def upsert(self, record: Any) -> None:
                raise KeyboardInterrupt

        monkeypatch.setattr(
            continuity_common, "_eidetic_get_backend", lambda *a, **k: _Interrupting()
        )

        record = _record()
        with pytest.raises(KeyboardInterrupt):
            continuity.remember(record, data_dir=tmp_path)
