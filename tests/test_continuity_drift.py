"""Part 6 of the ``tests/test_continuity.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from embodiment import continuity
from embodiment.continuity import common as continuity_common
from tests import _continuity_support
from tests._continuity_support import (
    _artifact,
    _fake_embed,
    _record,
)

clean_store_env = _continuity_support.clean_store_env

# ---------------------------------------------------------------------------
# to_dict() shapes
# ---------------------------------------------------------------------------


class TestOutcomeShapes:
    def test_degradation_to_dict_omits_exception_when_none(self) -> None:
        degradation = continuity.Degradation(
            subsystem="eidetic",
            stage="remember",
            code=continuity.CODE_IMPORT_FAILED,
            reason="x",
        )
        assert "exception" not in degradation.to_dict()

    def test_degradation_to_dict_includes_exception_when_set(self) -> None:
        degradation = continuity.Degradation(
            subsystem="eidetic",
            stage="remember",
            code=continuity.CODE_SUBSYSTEM_ERROR,
            reason="x",
            exception="RuntimeError",
        )
        assert degradation.to_dict()["exception"] == "RuntimeError"

    def test_degradation_no_longer_carries_an_exit_code(self) -> None:
        """The subprocess model leaked ``exit_code`` into the public shape.
        In-process there is no exit code, and inventing one would be a lie."""
        assert not hasattr(
            continuity.Degradation(subsystem="s", stage="t", code="c", reason="r"), "exit_code"
        )

    def test_remember_outcome_round_trips_as_json(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        outcome = continuity.remember(_record(), data_dir=tmp_path)
        data = outcome.to_dict()
        assert "degradation" not in data
        json.dumps(data)

    def test_remember_outcome_includes_degradation_when_present(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "gone")
        data = continuity.remember(_record(), data_dir=tmp_path).to_dict()
        assert data["degradation"]["code"] == continuity.CODE_IMPORT_FAILED
        json.dumps(data)

    def test_recall_outcome_round_trips_as_json(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        outcome = continuity.recall("hi", data_dir=tmp_path, mode="exact")
        data = outcome.to_dict()
        assert "degradation" not in data
        json.dumps(data)

    def test_recall_outcome_includes_degradation_when_present(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "gone")
        data = continuity.recall("hi", data_dir=tmp_path).to_dict()
        assert data["degradation"]["code"] == continuity.CODE_IMPORT_FAILED
        json.dumps(data)

    def test_assess_outcome_round_trips_as_json(self, tmp_path: Path) -> None:
        outcome = continuity.assess(_artifact(tmp_path), embed_fn=_fake_embed)
        data = outcome.to_dict()
        assert "degradation" not in data
        json.dumps(data)

    def test_assess_outcome_includes_degradation_when_present(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_COHERENCE_IMPORT_ERROR", "gone")
        data = continuity.assess(_artifact(tmp_path)).to_dict()
        assert data["degradation"]["code"] == continuity.CODE_IMPORT_FAILED
        json.dumps(data)

    def test_every_public_name_is_exported(self) -> None:
        for name in continuity.__all__:
            assert hasattr(continuity, name), name


# ---------------------------------------------------------------------------
# scope/visibility drift test — eidetic docs/contract.md §4
# ---------------------------------------------------------------------------

# Frozen from eidetic-cli's docs/contract.md machine-readable block. These are
# the literals this module's constants are pinned against even when no sibling
# eidetic-cli checkout is available to compare live (e.g. a bare CI checkout of
# embodiment alone) — see the live comparison below.
_FROZEN_CONTRACT_VERSION = "1"


_FROZEN_DEFAULT_VISIBILITY = "public"


_FROZEN_PRIVATE_REQUIRES_EXPLICIT_FLAG = "true"


_FROZEN_SCOPE_NAMING = "culture.yaml-suffix-per-repo"


class TestContractDrift:
    """§4 tells every consumer to pin its own scope/visibility flags with its
    OWN drift test rather than trusting they happen to agree. Importing eidetic
    instead of shelling out to it does not change that — if anything it raises
    the stakes, because the flags are now Python defaults rather than argv."""

    def test_default_visibility_matches_the_frozen_contract_literal(self) -> None:
        assert continuity.DEFAULT_VISIBILITY == _FROZEN_DEFAULT_VISIBILITY

    def test_private_requires_explicit_flag_matches_the_frozen_literal(self) -> None:
        assert continuity.PRIVATE_REQUIRES_EXPLICIT_FLAG is True

    def test_scope_naming_convention_matches_the_frozen_literal(self) -> None:
        assert continuity.SCOPE_NAMING_CONVENTION == _FROZEN_SCOPE_NAMING

    def test_default_scope_matches_eidetics_own_default(self) -> None:
        assert continuity.DEFAULT_SCOPE == "default"

    def test_a_no_visibility_call_writes_a_public_record(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """Proves PRIVATE_REQUIRES_EXPLICIT_FLAG is honoured by construction —
        checked on the stored record, which is what actually matters, rather
        than on an argv the in-process seam no longer builds."""
        continuity.remember(_record(id="r1"), data_dir=tmp_path)

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact")

        assert outcome.records[0]["scope"]["visibility"] == "public"

    def test_private_is_reachable_only_via_an_explicit_argument(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        continuity.remember(_record(id="r1"), data_dir=tmp_path, visibility="private")

        outcome = continuity.recall("hello", data_dir=tmp_path, mode="exact", visibility="private")

        assert outcome.records[0]["scope"]["visibility"] == "private"

    def test_defaults_match_eidetics_live_argparse_defaults(self) -> None:
        """Now that eidetic is imported, its real defaults are readable — pin
        against the code, not only against the doc."""
        import argparse

        from eidetic.cli._commands import recall as eidetic_recall
        from eidetic.cli._commands import remember as eidetic_remember

        for verb, module in (("remember", eidetic_remember), ("recall", eidetic_recall)):
            sub = argparse.ArgumentParser().add_subparsers()
            module.register(sub)
            defaults = {action.dest: action.default for action in sub.choices[verb]._actions}
            assert defaults["scope"] == continuity.DEFAULT_SCOPE, verb
            assert defaults["visibility"] == continuity.DEFAULT_VISIBILITY, verb

    def _find_sibling_contract_doc(self) -> Path | None:
        """Best-effort locate a sibling eidetic-cli checkout's docs/contract.md.

        Tries an explicit override env var first, then candidates covering a
        normal sibling checkout (``../eidetic-cli``) and a worktree one level
        deeper (``../../eidetic-cli`` — this repo's
        ``../.worktrees.embodiment/<name>/`` convention). Returns ``None``
        rather than raising when nothing is reachable.
        """
        override = os.environ.get("EMBODIMENT_TEST_EIDETIC_CONTRACT")
        if override:
            candidate = Path(override)
            return candidate if candidate.is_file() else None

        repo_root = Path(__file__).resolve().parents[1]
        for candidate in (
            repo_root.parent / "eidetic-cli" / "docs" / "contract.md",
            repo_root.parent.parent / "eidetic-cli" / "docs" / "contract.md",
        ):
            if candidate.is_file():
                return candidate
        return None

    def test_drift_against_the_live_contract_doc_when_reachable(self) -> None:
        """Opportunistic live-drift check (§4's suggested pattern). Skips —
        never fails — when no sibling checkout is reachable; the frozen-literal
        tests above still guard that case."""
        contract_path = self._find_sibling_contract_doc()
        if contract_path is None:
            pytest.skip(
                "no sibling eidetic-cli checkout found (set "
                "EMBODIMENT_TEST_EIDETIC_CONTRACT to its docs/contract.md)"
            )
        match = re.search(
            r"```text\n(.*?)\n```", contract_path.read_text(encoding="utf-8"), re.DOTALL
        )
        assert match is not None, "contract.md is missing its machine-readable block"
        fields: dict[str, str] = {}
        for line in match.group(1).splitlines():
            key, _, value = line.strip().partition(":")
            if value:
                fields[key.strip()] = value.strip()

        assert fields.get("version") == _FROZEN_CONTRACT_VERSION
        assert fields.get("default_visibility") == continuity.DEFAULT_VISIBILITY
        assert (
            fields.get("private_requires_explicit_flag") == _FROZEN_PRIVATE_REQUIRES_EXPLICIT_FLAG
        )
        assert fields.get("scope_naming") == continuity.SCOPE_NAMING_CONVENTION


def test_python_version_guard() -> None:
    """The seam relies on 3.12 generics/typing already required by pyproject."""
    assert sys.version_info >= (3, 12)


class TestAnchorEdgeCases:
    """`data_dir is None` was not the whole check.

    Found by an independent review (`ask-colleague review`) of this branch: an
    empty string passes `is not None`, and an empty EIDETIC_DATA_DIR almost
    certainly reads as *unset* — dropping eidetic back to the git-toplevel probe,
    which is the exact leak the anchor exists to prevent.
    """

    @pytest.mark.parametrize("bad", ["", "   ", "\t", None])
    def test_an_unusable_anchor_degrades_before_touching_the_store(self, bad):
        outcome = continuity.remember(_record(id="x"), data_dir=bad)
        assert outcome.ok is False
        assert outcome.degradation is not None
        assert outcome.degradation.code == continuity.CODE_NO_STORAGE_ANCHOR

    @pytest.mark.parametrize("bad", ["", "   ", None])
    def test_recall_refuses_the_same_way(self, bad):
        outcome = continuity.recall("anything", data_dir=bad)
        assert outcome.ok is False
        assert outcome.degradation.code == continuity.CODE_NO_STORAGE_ANCHOR

    def test_a_relative_anchor_is_resolved_not_refused(self, tmp_path, monkeypatch):
        """A caller passing a relative path pinned it deliberately; make it absolute."""
        monkeypatch.chdir(tmp_path)
        resolved = continuity._usable_anchor("store")
        assert resolved is not None
        assert resolved.is_absolute()
        assert resolved == (tmp_path / "store").resolve()

    def test_a_real_anchor_survives_validation(self, tmp_path):
        assert continuity._usable_anchor(tmp_path) == tmp_path.resolve()
