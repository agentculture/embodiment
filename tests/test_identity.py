"""Tests for the resolved-identity seam (task t11).

``embodiment.identity`` resolves a teammate identity (e.g. "Gwen") for a
*consuming rig* — mirroring colleague's ``identity.py`` resolution order
(culture.yaml top-level ``nick:``, else the first agent block's ``suffix:``,
then ``.colleague/identity.json``'s ``"as"`` key, repo before user-home) —
without importing colleague and without any third-party/PyYAML dependency.

Two acceptance criteria drive this file (see
``docs/specs/2026-07-24-gwen-loop-presence-continuity.md``):

1. Identity resolves *only* from explicit host configuration. It is NEVER
   inferred from a model name — ``resolve_identity`` never reads a ``model:``
   field at all. A test swaps model names (and, separately, plants a
   model-shaped identity string in a ``model:`` field with no nick/suffix
   anywhere) and asserts the resolved identity is unaffected / absent.
2. embodiment's own ``whoami``/``doctor`` CLI output is byte-identical
   whether or not a Gwen configuration exists in some *other*,
   consuming-rig fixture directory — because those commands only ever read
   *this* repo's own ``culture.yaml`` (``find_culture_yaml()`` walks up from
   ``__file__``, never from the caller's cwd or an arbitrary path).
"""

from __future__ import annotations

import json
from pathlib import Path

from embodiment.identity import resolve_identity
from tests._identity_support import (
    _home,
    _repo,
    _write,
    _write_identity_json,
)

# ---------------------------------------------------------------------------
# resolve_identity — culture.yaml top-level nick: (primary source)
# ---------------------------------------------------------------------------


def test_resolve_identity_from_culture_yaml_nick(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "nick: gwen\nsome_other: field\n")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "gwen"


def test_resolve_identity_nick_strips_whitespace_and_quotes(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "nick:   'gwen'   \n")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "gwen"


def test_resolve_identity_nick_found_mid_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "version: 1\nmesh: main\nnick: gwen\n")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "gwen"


def test_resolve_identity_indented_nick_is_not_top_level(tmp_path: Path) -> None:
    """A nested ``nick:`` (e.g. under ``agents:``) must not count as top-level."""
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "agents:\n  - nick: nested\n    backend: colleague\n")

    # No top-level nick, no suffix: — falls through to nothing (identity.json absent).
    assert resolve_identity(repo, user_home=_home(tmp_path)) is None


def test_resolve_identity_empty_nick_falls_through(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "nick:\n")

    assert resolve_identity(repo, user_home=_home(tmp_path)) is None


# ---------------------------------------------------------------------------
# resolve_identity — first agent block's suffix: (the canonical template shape)
# ---------------------------------------------------------------------------


def test_resolve_identity_from_agent_suffix(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(
        repo / "culture.yaml",
        "agents:\n- suffix: gwen\n  backend: colleague\n  model: whatever-model\n",
    )

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "gwen"


def test_resolve_identity_top_level_nick_wins_over_suffix(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "nick: top-nick\nagents:\n- suffix: agent-suffix\n")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "top-nick"


def test_resolve_identity_suffix_first_agent_only(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(
        repo / "culture.yaml",
        "agents:\n- suffix: first\n  backend: colleague\n- suffix: second\n",
    )

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "first"


def test_resolve_identity_suffix_strips_quotes_and_whitespace(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "agents:\n- suffix:  'gwen' \n")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "gwen"


# ---------------------------------------------------------------------------
# resolve_identity — .colleague/identity.json fallback (secondary source)
# ---------------------------------------------------------------------------


def test_resolve_identity_from_identity_json(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_identity_json(repo, "gwen")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "gwen"


def test_resolve_identity_culture_yaml_wins_over_identity_json(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "nick: yaml-nick\n")
    _write_identity_json(repo, "json-nick")

    assert resolve_identity(repo, user_home=_home(tmp_path)) == "yaml-nick"


def test_resolve_identity_identity_json_missing_as_key(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    identity_file = repo / ".colleague" / "identity.json"
    identity_file.parent.mkdir(parents=True, exist_ok=True)
    identity_file.write_text(json.dumps({"other": "stuff"}), encoding="utf-8")

    assert resolve_identity(repo, user_home=_home(tmp_path)) is None


def test_resolve_identity_identity_json_empty_as_skipped(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_identity_json(repo, "")

    assert resolve_identity(repo, user_home=_home(tmp_path)) is None


def test_resolve_identity_identity_json_malformed_degrades_to_none(tmp_path: Path) -> None:
    """Never raises: malformed JSON degrades to None, matching the never-raise rule."""
    repo = _repo(tmp_path)
    identity_file = repo / ".colleague" / "identity.json"
    identity_file.parent.mkdir(parents=True, exist_ok=True)
    identity_file.write_text("{not valid json", encoding="utf-8")

    assert resolve_identity(repo, user_home=_home(tmp_path)) is None


def test_resolve_identity_user_level_identity_json(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = _home(tmp_path)
    _write_identity_json(home, "user-gwen")

    assert resolve_identity(repo, user_home=home) == "user-gwen"


def test_resolve_identity_repo_identity_json_shadows_user(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = _home(tmp_path)
    _write_identity_json(repo, "repo-gwen")
    _write_identity_json(home, "user-gwen")

    assert resolve_identity(repo, user_home=home) == "repo-gwen"


# ---------------------------------------------------------------------------
# resolve_identity — nothing present
# ---------------------------------------------------------------------------


def test_resolve_identity_none_when_nothing_present(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert resolve_identity(repo, user_home=_home(tmp_path)) is None


def test_resolve_identity_default_user_home_is_not_required(tmp_path: Path) -> None:
    """user_home is optional; omitting it must not raise (defaults to Path.home())."""
    repo = _repo(tmp_path)
    _write(repo / "culture.yaml", "nick: gwen\n")

    assert resolve_identity(repo) == "gwen"
