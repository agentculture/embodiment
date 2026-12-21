"""Release docs: the retired index, the code map, the changelog and the personas section."""

from __future__ import annotations

import pytest

from tests import _release_docs_support as support
from tests._release_docs_support import (
    _REPO_ROOT,
    PERSONA_MESH_TERMS,
    PROBE_DAY,
    READING_TERMS,
    _section,
)

explain_root = support.explain_root
readme = support.readme


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_describes_retrieve_retired_index_and_read_aloud(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = request.getfixturevalue(surface)
    missing = [t for t in READING_TERMS if t not in text]
    assert not missing, f"{surface} lacks {missing}"
    lowered = text.lower()
    assert "no switch back" in lowered
    assert PROBE_DAY in text, "measured claims cite the 2026-10-26 probes"
    assert "(t9)" in lowered, "the live acceptance is named"
    assert "library-queried-and-heard" in text, "t9 cites its live results"
    assert "by ear" in lowered, "the tap-to-sound figures are estimates, not timed"
    assert "6 s" in text, "the cold figure that misses the 5 s bar is published"
    assert "(t9) passed" not in lowered, "t9 ran; its cold figure missed the bar"


def test_readme_status_does_not_claim_the_old_index_or_threshold_for_the_library(
    readme: str,
) -> None:
    status = _section(readme, "Status")
    assert "uncalibrated for library text" not in status
    assert "not calibrated on library text" not in status
    assert "no similarity floor" in status


def test_claude_md_code_map_has_no_live_sync_and_says_the_index_is_unused() -> None:
    claude = (_REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "LibrarySync: bounded ticks" not in claude
    assert "reading-positions.json" in claude
    assert "retrieve.py" in claude
    assert "not yet deleted" in claude
    assert "uncalibrated for library text" not in claude
    assert not (_REPO_ROOT / "embodiment" / "library" / "sync.py").exists()


def test_changelog_names_the_release_removal_and_its_rollback() -> None:
    changelog = (_REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    start = changelog.index("## [0.23.0]")
    section = changelog[start : changelog.index("\n## [", start + 1)].lower()
    assert "removes the local library index" in section
    assert "deletes its file once" in section
    assert "no switch back" in section
    assert "previous release" in section
    assert "not yet done" in section
    assert "t9" in section


def test_version_is_0_28_1() -> None:
    pyproject = (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.28.1"' in pyproject


def test_choose_section_is_described_as_built() -> None:
    """t4: the approved mockup's Choose section control shipped in 0.23.2."""
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    claude = (_REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert 'Not built: the "Choose section"' not in readme
    assert 'no "Choose section" control' not in claude
    assert "Choose section" in readme
    assert "Choose section" in claude


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_describes_personas_models_and_the_mesh(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = " ".join(request.getfixturevalue(surface).lower().split())
    missing = [term for term in PERSONA_MESH_TERMS if term not in text]
    assert not missing, f"{surface} lacks {missing}"


def test_the_personas_section_says_released_not_a_branch() -> None:
    """Review of #119: after #117 merged, the docs still called 0.24.0 unreleased."""
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    explain = _REPO_ROOT / "embodiment" / "explain"
    root = "".join(  # the root entry is held in these four files
        (explain / name).read_text(encoding="utf-8")
        for name in ("catalog.py", "catalog_root_a.py", "catalog_root_b.py", "catalog_commands.py")
    )
    for text in (readme, root):
        assert "Released in 0.24.0 (#117" in text
        assert "Unreleased (0.24.0" not in text
