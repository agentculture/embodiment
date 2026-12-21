"""Shared fakes and helpers of the turn tests (split from test_turn.py)."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Any

import pytest

from embodiment.contract import ModelResponse, ToolCall
from embodiment.tools import ToolRegistry, bind_tools
from embodiment.turn import TurnConfig, TurnResult, turn

REPO_ROOT = Path(__file__).resolve().parents[1]


ARCHIVE_TAG = "archive/pre-realtime-0.14.0"


LOOP_PATH = "embodiment/loop.py"  # its path at the archive tag, before the loop became a package


# ── fake seams ────────────────────────────────────────────────────────────────


class Scripted:
    """A ``complete`` that returns a scripted response per call and counts them."""

    def __init__(self, *responses: ModelResponse) -> None:
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> ModelResponse:
        self.calls.append([dict(m) for m in messages])
        if not self.responses:
            raise AssertionError("the seam was called more times than the script allows")
        return self.responses.pop(0)

    @property
    def count(self) -> int:
        return len(self.calls)


def _says(text: str, *, completion_tokens: int = 7) -> ModelResponse:
    return ModelResponse(content=text, completion_tokens=completion_tokens)


def _calls(name: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(
        content="",
        tool_calls=[ToolCall(id="c1", name=name, arguments=arguments)],
        completion_tokens=5,
    )


# ── criterion 2 ───────────────────────────────────────────────────────────────


def _archived_loop() -> bytes:
    """``loop.py`` as of the archived-core tag, or skip when the tag is absent."""
    tags = subprocess.run(  # nosec B603 - fixed argv, shell=False, no user input
        ["git", "tag", "--list", ARCHIVE_TAG],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if tags.returncode != 0 or not tags.stdout.strip():
        pytest.skip(f"archive tag {ARCHIVE_TAG} is not present in this checkout")
    show = subprocess.run(  # nosec B603 - fixed argv, shell=False, no user input
        ["git", "show", f"{ARCHIVE_TAG}:{LOOP_PATH}"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if show.returncode != 0:
        pytest.skip(f"{LOOP_PATH} is not readable at {ARCHIVE_TAG}")
    return show.stdout


def _definitions(tree: ast.Module) -> dict[str, str]:
    """``name -> ast.dump`` of every top-level class, function and constant in *tree*."""
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            found[node.name] = ast.dump(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = ast.dump(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            found[node.target.id] = ast.dump(node)
    return found


# ── fix 2: registered tools that never reached the wire ───────────────────────


def _bound_seam(registry: ToolRegistry, *responses: ModelResponse) -> Any:
    """A schema-aware seam wrapped through :func:`bind_tools`."""
    script = list(responses)
    return bind_tools(lambda messages, *, tools: script.pop(0), registry)


# ── the structural never-silent guard ─────────────────────────────────────────


def _exit_clean() -> TurnResult:
    return turn("שלום", Scripted(_says("שלום לך.")))


def _exit_empty_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("")))


def _exit_whitespace_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("  \n\t ")))


def _exit_truncated_with_prose() -> TurnResult:
    return turn(
        "שלום", Scripted(_says("חצי", completion_tokens=16)), config=TurnConfig(max_tokens=16)
    )


def _exit_truncated_without_prose() -> TurnResult:
    return turn("שלום", Scripted(_says("", completion_tokens=16)), config=TurnConfig(max_tokens=16))


def _exit_truncated_whitespace_prose() -> TurnResult:
    return turn(
        "שלום", Scripted(_says(" ", completion_tokens=16)), config=TurnConfig(max_tokens=16)
    )


def _exit_seam_raises() -> TurnResult:
    def dead(messages: list[dict[str, Any]]) -> ModelResponse:
        raise ConnectionError("gateway is down")

    return turn("שלום", dead)


def _exit_seam_raises_after_speaking() -> TurnResult:
    state = {"n": 0}

    def flaky(messages: list[dict[str, Any]]) -> ModelResponse:
        state["n"] += 1
        if state["n"] == 1:
            said = _calls("ping")
            said.content = "רגע."
            return said
        raise ConnectionError("died mid-turn")

    registry = ToolRegistry()
    registry.register("ping", {}, lambda: "pong")
    return turn("שלום", bind_tools(lambda m, *, tools: flaky(m), registry), tools=registry)


def _exit_budget_exhausted() -> TurnResult:
    registry = ToolRegistry()
    registry.register("clock", {}, lambda: "12:00")
    calls = {"n": 0}

    def seam(messages: list[dict[str, Any]], *, tools: Any) -> ModelResponse:
        calls["n"] += 1
        return ModelResponse(
            content="",
            tool_calls=[ToolCall(id=f"c{calls['n']}", name="clock", arguments={})],
            completion_tokens=3,
        )

    return turn(
        "שלום",
        bind_tools(seam, registry),
        tools=registry,
        config=TurnConfig(max_steps=3),
    )


def _exit_tool_raises() -> TurnResult:
    def boom() -> str:
        raise RuntimeError("kaboom")

    registry = ToolRegistry()
    registry.register("boom", {}, boom)
    seam = Scripted(_calls("boom"), _says(""))
    return turn("שלום", bind_tools(lambda m, *, tools: seam(m), registry), tools=registry)


def _exit_blank_configured_fallback() -> TurnResult:
    return turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text="   "))


def _exit_invisible_only_completion() -> TurnResult:
    """NBSP + ZWSP: ``.strip()`` leaves the ZWSP, and a TTS says nothing."""
    return turn("שלום", Scripted(_says(" ​")), config=TurnConfig(fallback_text="ok"))


def _exit_punctuation_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("...")))


def _exit_bom_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("﻿")))


def _exit_emoji_only_completion() -> TurnResult:
    return turn("שלום", Scripted(_says("🙂")))


def _exit_punctuation_only_fallback() -> TurnResult:
    return turn("שלום", Scripted(_says("")), config=TurnConfig(fallback_text="..."))


def _exit_blank_everything() -> TurnResult:
    cfg = TurnConfig(fallback_text="\n", truncation_suffix=" ", max_tokens=16)
    return turn("שלום", Scripted(_says("  ", completion_tokens=16)), config=cfg)


EVERY_REACHABLE_EXIT = {
    "clean": _exit_clean,
    "empty-completion": _exit_empty_completion,
    "whitespace-only-completion": _exit_whitespace_only_completion,
    "truncated-with-prose": _exit_truncated_with_prose,
    "truncated-without-prose": _exit_truncated_without_prose,
    "truncated-whitespace-prose": _exit_truncated_whitespace_prose,
    "seam-raises": _exit_seam_raises,
    "seam-raises-after-speaking": _exit_seam_raises_after_speaking,
    "budget-exhausted": _exit_budget_exhausted,
    "tool-raises": _exit_tool_raises,
    "blank-configured-fallback": _exit_blank_configured_fallback,
    "blank-everything": _exit_blank_everything,
    "invisible-only-completion": _exit_invisible_only_completion,
    "punctuation-only-completion": _exit_punctuation_only_completion,
    "bom-only-completion": _exit_bom_only_completion,
    "emoji-only-completion": _exit_emoji_only_completion,
    "punctuation-only-fallback": _exit_punctuation_only_fallback,
}


#: Exits whose seam returned content that is NON-BLANK after ``.strip()``. The
#: model answered on every one of them, so none may be reported as empty.
EXITS_WITH_NONBLANK_CONTENT = frozenset(
    {
        "clean",
        "truncated-with-prose",
        "seam-raises-after-speaking",
        "punctuation-only-completion",
        "emoji-only-completion",
        "invisible-only-completion",
        "bom-only-completion",
    }
)
