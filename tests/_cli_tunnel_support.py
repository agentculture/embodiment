"""Shared fakes, helpers and fixtures for the `test_cli_tunnel` parts (moved verbatim)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from embodiment.cli import main

_REPO_ROOT = Path(__file__).resolve().parent.parent


_MODULE_PATH = _REPO_ROOT / "embodiment" / "cli" / "_commands" / "tunnel.py"


_README_PATH = _REPO_ROOT / "README.md"


def _assert_structured_user_error(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "hint:" in err


# --- criterion 3: never invokes cultureflare with --apply -------------------


def _iter_string_constants(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node
