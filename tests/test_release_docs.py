"""Release docs for the first daemon release — plan task t22.

The three acceptance criteria, verbatim:

1. a test asserts the ``explain`` root text and the README contain the
   software-presence boundary and the not-yet list
2. README's status section says the daemon's usefulness is unmeasured and that
   acceptance was on one rig, citing t21's result file
3. ``markdownlint-cli2``, the rubric gate and ``version-check`` pass

Criterion 3 is CI's, not this file's. Criteria 1 and 2 are pinned here against
the REAL ``README.md`` and the REAL ``explain`` root entry, so a later edit
that softens either surface goes red instead of drifting. The not-yet list is
one tuple below, shared by both assertions: the README and ``explain`` are two
renderings of one boundary and must not disagree about what is missing.
"""

from __future__ import annotations

import pytest

from embodiment.cli import main
from embodiment.explain.catalog import ENTRIES
from tests import _release_docs_support as support
from tests._release_docs_support import (
    BOUNDARY_SENTENCE,
    LIBRARY_TERMS,
    NAME_COLLISION,
    NOT_YET,
    RECALL_RESULTS_FILE,
    SHIPPED_NOT_LISTED,
    STILL_UNMEASURED,
    T21_RESULT_FILE,
    TOOLS_BOUND,
    _section,
)

explain_root = support.explain_root
readme = support.readme


def test_explain_prints_the_catalog_root_entry(capsys: pytest.CaptureFixture[str]) -> None:
    # Guard the fixture above: what ``embodiment explain`` prints IS the root
    # entry, so the assertions below are about the shipped text.
    rc = main(["explain"])
    assert rc == 0
    assert ENTRIES[()].strip() in capsys.readouterr().out


# --- criterion 1: boundary + not-yet list, on both surfaces -----------------


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_states_software_presence_boundary(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = request.getfixturevalue(surface).lower()
    assert BOUNDARY_SENTENCE in text
    for phrase in NAME_COLLISION:
        assert phrase in text, f"{surface} does not name the {phrase!r} collision"


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_has_the_not_yet_list(surface: str, request: pytest.FixtureRequest) -> None:
    text = request.getfixturevalue(surface)
    section = _section(text, "Not yet").lower()
    missing = [phrase for phrase in NOT_YET if phrase not in section]
    assert not missing, f"{surface} 'Not yet' section lacks {missing}"


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_not_yet_list_no_longer_lists_what_shipped(
    surface: str, request: pytest.FixtureRequest
) -> None:
    section = _section(request.getfixturevalue(surface), "Not yet")
    headings = [ln.lower() for ln in section.splitlines() if ln.startswith("- **")]
    assert headings, f"{surface} 'Not yet' has no items"
    for shipped in SHIPPED_NOT_LISTED:
        assert not [h for h in headings if h.startswith(f"- **{shipped}")], shipped


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_names_both_tools_and_no_empty_registry(
    surface: str, request: pytest.FixtureRequest
) -> None:
    section = _section(request.getfixturevalue(surface), "Not yet").lower()
    for tool in TOOLS_BOUND:
        assert f"`{tool}`" in section, f"{surface} does not name the {tool} tool"
    assert "empty tool registry" not in section, "the registry is no longer empty (d7, d8)"


# --- criterion 2: README status — unmeasured, one rig, t21's result file ----


def test_readme_status_says_unmeasured_on_one_rig_and_cites_t21(readme: str) -> None:
    status = _section(readme, "Status").lower()
    assert "unmeasured" in status
    assert "one rig" in status
    assert T21_RESULT_FILE in status


def test_readme_status_does_not_claim_the_app_is_unbuilt(readme: str) -> None:
    # The 0.15.0 README said "planned, not built". That sentence is now false
    # and must not survive into the daemon release.
    status = _section(readme, "Status").lower()
    assert "planned, not built" not in status


def test_readme_status_names_what_is_still_unmeasured(readme: str) -> None:
    status = _section(readme, "Status").lower()
    missing = [phrase for phrase in STILL_UNMEASURED if phrase not in status]
    assert not missing, f"README Status does not say these are unmeasured: {missing}"


def test_readme_status_cites_the_recall_measurement_it_quotes(readme: str) -> None:
    # t18's file landed; t23 applied it. Every recall number the README quotes
    # comes with the file it came from and stays marked provisional.
    status = _section(readme, "Status")
    assert RECALL_RESULTS_FILE in status
    assert "0.715" in status
    assert "n = " in status
    lowered = status.lower()
    assert "uncalibrated" not in lowered, "the threshold is calibrated, provisionally"
    assert "forthcoming" not in lowered, "the recall measurement is published"
    assert "40 s clip deadline" not in lowered, "the stt clock is measured now"


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_no_surface_still_calls_the_old_threshold_the_default(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = request.getfixturevalue(surface)
    assert "`0.78`" not in text
    assert "<date>-recall-gemma2" not in text


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_describes_the_library_read_path(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = request.getfixturevalue(surface)
    lowered = text.lower()
    missing = [t for t in LIBRARY_TERMS if t.lower() not in lowered]
    assert not missing, f"{surface} lacks {missing}"


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_points_at_the_library_measurement(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = request.getfixturevalue(surface)
    assert "2026-10-24-library.md" in text
    assert "33" in text  # the transcripts that reached the library that day


def test_readme_status_reports_library_retrieval_as_measured_once(readme: str) -> None:
    status = _section(readme, "Status").lower()
    assert "measured once" in status
    assert "19 of 32" in status
    assert "no longer exists" in status
    assert "unmeasured" in status
    assert "value is unmeasured" in status
