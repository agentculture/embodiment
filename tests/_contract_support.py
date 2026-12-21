"""Shared fakes and helpers of the contract tests (split from test_contract.py)."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from typing import Any

from embodiment import contract

PACKAGE_ROOT = Path(contract.__file__).resolve().parent


# --- purity ---------------------------------------------------------------


def _module_level_imports(path: Path) -> list[str]:
    """Top-level module names imported at module scope in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module.split(".")[0])
    return names


def _all_imports(path: Path) -> list[str]:
    """Every module name imported anywhere in ``path`` (module scope or inside a def)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module.split(".")[0])
    return names


def _contract_files() -> list[Path]:
    """``contract.py`` and the ``contract_*.py`` siblings it re-exports from."""
    return [Path(contract.__file__), *sorted(PACKAGE_ROOT.glob("contract_*.py"))]


def _allowed(path: Path, *, anywhere: bool) -> None:
    """Stdlib only, except that the contract's own siblings may import each other."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = ast.walk(tree) if anywhere else tree.body
    for node in nodes:
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules = [node.module]
        else:
            continue
        for module in modules:
            top = module.split(".")[0]
            assert (
                top in sys.stdlib_module_names
                or top == "__future__"
                or module.startswith("embodiment.contract_")
            ), (path.name, module)


# --- field parity ---------------------------------------------------------

EXPECTED_FIELDS: dict[str, tuple[str, ...]] = {
    "ToolCall": ("id", "name", "arguments"),
    "ModelResponse": (
        "content",
        "tool_calls",
        "prompt_tokens",
        "completion_tokens",
        "reasoning",
    ),
    "Usage": ("prompt_tokens", "completion_tokens", "total_tokens"),
    "WorkStats": (
        "request",
        "engine",
        "model",
        "started_at",
        "duration_seconds",
        "model_turns",
        "step_count",
        "tool_counts",
        "files_changed",
        "bytes_written",
        "reasoning_chars",
        "reasoning_bytes",
        "answer_chars",
        "answer_bytes",
    ),
    "SubResult": (
        "task_id",
        "engine",
        "model",
        "status",
        "summary",
        "changed_files",
        "usage",
        "role",
        "parent",
    ),
    "ContextPacket": (
        "original",
        "interpretation",
        "confidence",
        "task_type",
        "omissions",
        "ack",
    ),
    "SensesRecord": ("point", "latency", "tokens", "degraded"),
    "SensesBlock": ("mode", "packet", "records", "injections", "chat"),
    "IncompletionRecord": ("reason", "evidence", "recommendation"),
    "Step": ("index", "tool", "arguments", "result", "ok"),
    "Task": (
        "id",
        "repo_path",
        "instruction",
        "context",
        "constraints",
        "engine",
        "watch",
        "goal",
        "acceptance",
        "attachments",
        "context_packet",
        "flight_repo_path",
    ),
    "TaskResult": (
        "task_id",
        "status",
        "summary",
        "changed_files",
        "steps",
        "usage",
        "stats",
        "artifacts_path",
        "error",
        "branch",
        "pr_url",
        "sub_results",
        "command",
        "destination",
        "announcement",
        "not_finished",
        "stopped_without_finish",
        "role",
        "mode",
        "acceptance_outcomes",
        "finish_recovered",
        "memory",
        "media",
        "senses",
        "incompletion",
        "continued_from",
    ),
}


# --- round-trips ----------------------------------------------------------


def _roundtrip(obj: Any) -> Any:
    """to_dict → JSON text → from_dict, so a round-trip proves JSON-safety too."""
    return type(obj).from_dict(json.loads(json.dumps(obj.to_dict())))


# --- the verbatim invariant -----------------------------------------------


VERBATIM_SAMPLES = [
    "  leading and trailing whitespace  ",
    "line one\nline two\n",
    "unicode: naïve café — ünïcödé 🌍",
    "\ttabbed\r\n",
    '{"looks": "like json"}',
    "",
]
