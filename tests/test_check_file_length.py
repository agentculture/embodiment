"""Tests for scripts/check-file-length.py, the 400-line cap gate."""

from __future__ import annotations

import importlib.util
import subprocess  # nosec B404 - fixed argv, no shell, runs the repo's own script
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check-file-length.py"
CITED_CLIENT = "embodiment/runs/client.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_file_length", SCRIPT_PATH)
    assert spec is not None  # nosec B101 - test setup invariant
    assert spec.loader is not None  # nosec B101 - test setup invariant
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()


def _write(repo: Path, rel: str, lines: int) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x = 1\n" * lines, encoding="utf-8")
    return str(path)


def _run(repo: Path, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = script.main(["--repo", str(repo), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_an_oversized_file_is_reported_and_exits_1(tmp_path, capsys):
    path = _write(tmp_path, "pkg/big.py", script.MAX_LINES + 1)
    code, out, err = _run(tmp_path, capsys, path)
    assert code == 1
    assert f"pkg/big.py: {script.MAX_LINES + 1} lines (max {script.MAX_LINES})" in err
    assert "1 of 1 file(s) over" in out


def test_a_file_at_exactly_the_cap_passes(tmp_path, capsys):
    path = _write(tmp_path, "pkg/exact.py", script.MAX_LINES)
    code, out, err = _run(tmp_path, capsys, path)
    assert code == 0
    assert err == ""
    assert "within" in out


def test_a_tsx_file_is_checked(tmp_path, capsys):
    path = _write(tmp_path, "web/src/Page.tsx", script.MAX_LINES + 1)
    code, _out, err = _run(tmp_path, capsys, path)
    assert code == 1
    assert "web/src/Page.tsx" in err


def test_the_cited_skills_are_excluded(tmp_path, capsys):
    path = _write(tmp_path, ".claude/skills/kit/run.py", script.MAX_LINES + 100)
    code, _out, err = _run(tmp_path, capsys, path)
    assert code == 0
    assert "not checked" in err
    assert not script.is_checked(".claude/skills/kit/run.py")


def test_the_cited_client_is_excluded_and_a_sibling_is_not(tmp_path, capsys):
    assert script.EXCLUDED_FILES == (CITED_CLIENT,)
    assert not script.is_checked(CITED_CLIENT)
    assert script.is_checked("embodiment/runs/other.py")
    path = _write(tmp_path, CITED_CLIENT, script.MAX_LINES + 100)
    code, _out, err = _run(tmp_path, capsys, path)
    assert code == 0
    assert "not checked" in err


@pytest.mark.parametrize("value", ["0", "-5", "abc"])
def test_max_rejects_a_non_positive_value_with_exit_1(tmp_path, capsys, value):
    path = _write(tmp_path, "pkg/small.py", 3)
    code, _out, err = _run(tmp_path, capsys, "--max", value, path)
    assert code == 1
    assert "error:" in err


def test_max_overrides_the_cap(tmp_path, capsys):
    path = _write(tmp_path, "pkg/small.py", 5)
    code, _out, err = _run(tmp_path, capsys, "--max", "4", path)
    assert code == 1
    assert "pkg/small.py: 5 lines (max 4)" in err


def test_the_script_on_the_repository_never_names_the_cited_client():
    # Nothing is asserted about the overall result: other files may be over the cap.
    proc = subprocess.run(  # nosec B603 - fixed argv, no shell
        [sys.executable, str(SCRIPT_PATH)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode in (0, 1)
    assert CITED_CLIENT not in proc.stderr
