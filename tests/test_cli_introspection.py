"""Tests for the introspection verbs: overview, cli overview, doctor."""

from __future__ import annotations

import argparse
import json

import pytest

from embodiment.cli import _build_parser, main
from embodiment.explain.catalog import ENTRIES

# --- catalog coverage -----------------------------------------------------


def _command_paths(
    parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()
) -> list[tuple[str, ...]]:
    """Every noun/verb path the parser actually registers.

    Walked from the live parser rather than a hand-maintained list, so a verb
    added without a catalog entry fails here instead of shipping undocumented.
    """
    paths: list[tuple[str, ...]] = []
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, subparser in action.choices.items():
            path = prefix + (name,)
            paths.append(path)
            paths.extend(_command_paths(subparser, path))
    return paths


def test_explain_catalog_covers_every_registered_command() -> None:
    """`Register a verb` means three edits; this is the one that gets forgotten.

    ``embodiment/explain/catalog/__init__.py`` is the agent-readable documentation
    surface, and the rubric gate checks it exists — but only for the paths it
    happens to probe. This walks the whole parser tree.
    """
    missing = sorted(path for path in _command_paths(_build_parser()) if path not in ENTRIES)
    assert not missing, (
        "these registered commands have no embodiment/explain/catalog/__init__.py entry: "
        f"{[' '.join(p) for p in missing]}"
    )


def test_catalog_documents_no_command_that_does_not_exist() -> None:
    """The reverse: a catalog entry for a removed verb is stale documentation."""
    registered = set(_command_paths(_build_parser())) | {(), ("embodiment",)}
    extra = sorted(path for path in ENTRIES if path not in registered)
    assert not extra, f"catalog entries with no registered command: {extra}"


# --- overview -------------------------------------------------------------


def test_overview_text(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["overview"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "# embodiment" in out
    assert "Identity" in out


def test_overview_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["overview", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subject"] == "embodiment"
    assert isinstance(payload["sections"], list)
    assert payload["sections"]


def test_overview_graceful_on_bad_path(capsys: pytest.CaptureFixture[str]) -> None:
    # Rubric contract: descriptive verbs never hard-fail on a missing target.
    rc = main(["overview", "/no/such/path/here"])
    assert rc == 0
    assert capsys.readouterr().out.strip()


# --- cli overview ---------------------------------------------------------


def test_cli_overview_text(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["cli", "overview"])
    assert rc == 0
    assert "# embodiment cli" in capsys.readouterr().out


def test_cli_overview_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["cli", "overview", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subject"] == "embodiment cli"
    assert isinstance(payload["sections"], list)


def test_cli_noun_bare_is_non_empty(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["cli"])
    assert rc == 0
    assert capsys.readouterr().out.strip()


def test_cli_overview_unknown_flag_structured_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # `cli overview` parse errors must route through the structured error
    # contract (error:/hint: + exit 1), not argparse's default stderr/exit 2.
    with pytest.raises(SystemExit) as exc:
        main(["cli", "overview", "--bogus"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "hint:" in err


# --- doctor ---------------------------------------------------------------


def test_doctor_text(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["doctor"])
    assert rc in (0, 1)
    assert "embodiment doctor" in capsys.readouterr().out


def test_doctor_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["doctor", "--json"])
    assert rc in (0, 1)
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload["healthy"], bool)
    assert isinstance(payload["checks"], list)
    assert payload["checks"]
    for check in payload["checks"]:
        assert {"id", "passed", "severity", "message", "remediation"} <= set(check)


def test_doctor_recognizes_declared_backend(capsys: pytest.CaptureFixture[str]) -> None:
    """The repo's own declared backend must be a known one — doctor stays healthy.

    Guards the backend-consistency invariant: a promotion that changes
    ``culture.yaml``'s backend without teaching ``doctor`` the matching prompt
    file would otherwise slip through (the shape tests above tolerate rc==1).
    """
    rc = main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    messages = " ".join(str(c["message"]) for c in payload["checks"])
    assert "unknown backend" not in messages
    assert rc == 0
    assert payload["healthy"] is True


# --- explain boundary ----


def test_explain_root_contains_software_presence_boundary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The software-presence boundary must be stated in explain output.

    Mirrors the README's boundary blockquote so users understand embodiment
    is software presence, not a physical robot body.
    """
    rc = main(["explain"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "software presence" in out.lower()
    assert "robot" in out.lower()
    assert "physical" in out.lower()


def test_explain_root_covers_loop_presence_identity_continuity(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The explain catalog must cover loop/presence/identity/continuity concepts.

    These seams are planned; the catalog should document them at a conceptual
    level so the rubric gate and introspection tests stay green.
    """
    rc = main(["explain"])
    assert rc == 0
    out = capsys.readouterr().out
    # Check for conceptual references to the seams
    out_lower = out.lower()
    assert "loop" in out_lower
    assert "presence" in out_lower
    assert "identity" in out_lower or "gwen" in out_lower
    assert "continuity" in out_lower or "memory" in out_lower or "eidetic" in out_lower
