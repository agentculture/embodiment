"""Release docs: the inlet's explain text and what D5 ships."""

from __future__ import annotations

import pytest

from embodiment.explain.catalog import ENTRIES
from tests import _release_docs_support as support
from tests._release_docs_support import _INLET_CODE_RE, _REPO_ROOT, STRIP_NAME, STRIP_SWITCH, _flat

explain_root = support.explain_root
readme = support.readme


def test_every_code_the_inlet_explain_text_names_exists_on_the_wire() -> None:
    from embodiment.arrivals import inlet
    from embodiment.http import guard, server

    wire = {
        value
        for module in (server, guard, inlet)
        for name, value in vars(module).items()
        if name.endswith("_CODE") and isinstance(value, str)
    }
    text = next(t for t in ENTRIES.values() if "POST /api/inlet/event" in str(t))
    # `inlet-credential` is the name of the state file, not a code.
    named = set(_INLET_CODE_RE.findall(str(text))) - {"inlet-credential"}
    assert named
    assert sorted(named - wire) == []


def test_the_inlet_explain_text_states_the_numbers_the_code_uses() -> None:
    from embodiment.arrivals import inlet, store

    text = str(next(t for t in ENTRIES.values() if "POST /api/inlet/event" in str(t)))
    assert f"more than {inlet.MAX_EVENTS_PER_WINDOW} events" in " ".join(text.split())
    assert f"or {inlet.MAX_EVENTS_PER_SOURCE_PER_WINDOW} from one" in " ".join(text.split())
    assert f"up to {store.MAX_TEXT_CHARS} characters" in " ".join(text.split())
    assert f"more than {int(store.MAX_EVENT_AGE_S // 3600)} hours old" in " ".join(text.split())
    for outcome in inlet.OUTCOMES:
        assert f"`{outcome}`" in text


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_says_what_d5_ships_and_that_the_strip_is_off_by_default(
    surface: str, request: pytest.FixtureRequest
) -> None:
    text = _flat(request.getfixturevalue(surface))
    assert "not built yet: the page's runs view" not in text
    assert "0.27.0" in text
    assert STRIP_NAME in text
    assert STRIP_SWITCH.lower() in text
    assert "is not built yet" not in text
    assert "docs/rollout-d5.md" in text


@pytest.mark.parametrize("surface", ["readme", "explain_root"])
def test_surface_marks_what_d5_did_not_verify(surface: str, request: pytest.FixtureRequest) -> None:
    text = request.getfixturevalue(surface)
    assert "NOT VERIFIED" in text
    for phrase in ("speaker and microphone", "embedding backend", "the rig"):
        assert phrase in text, phrase


def test_claude_md_says_d5_is_released_and_the_strip_is_built() -> None:
    claude = _flat((_REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8"))
    assert "d5 is being built" not in claude
    assert "on disk and unwired: web push" not in claude
    assert "not built (planned): arrivals in the audio, the page's runs view" not in claude
    assert "0.27.0" in claude
    assert "the still strip is not built yet" not in claude
    assert STRIP_SWITCH.lower() in claude
    assert "not verified" in claude
    assert "docs/rollout-d5.md" in claude


def test_the_changelog_has_the_d5_entry_and_names_the_rollback() -> None:
    changelog = (_REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    start = changelog.index("## [0.27.0]")
    section = _flat(changelog[start : changelog.index("\n## [", start + 1)])
    assert "docs/rollout-d5.md" in section
    assert "previous release" in section
    assert "not built yet" in section
    assert "not verified" in section


def test_the_status_explain_text_names_every_d5_block() -> None:
    text = ENTRIES[("status",)]
    for key in ("`inlet`", "`arrivals`", "`arrival_audio`", "`push`", "`context_strip`"):
        assert key in text, key
