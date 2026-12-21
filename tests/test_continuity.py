"""Tests for :mod:`embodiment.continuity` — the in-process eidetic/coherence seam.

Deviation **d2** replaced t13's subprocess adapter with direct, module-scope
imports of ``eidetic`` and ``coherence``. These tests changed shape with it:
there are no fake CLI executables on ``PATH`` any more, because there is no
``PATH`` lookup to fake. The happy paths run against the **real** libraries
(that is the point of importing them), and only the failure paths use fakes.

Everything here is still hermetic:

* every eidetic call is anchored at a throwaway ``tmp_path`` store — no real
  memory store is ever read or written;
* every coherence call injects an ``embed_fn``, so no embedding endpoint is
  ever dialled;
* nothing is written outside ``tmp_path``.

Four things are pinned:

* **Posture** — the module imports eidetic/coherence at *module scope* (d2's
  actual content), imports no ``colleague``, spawns no subprocess, and still
  defines no store/scoring/embedding logic of its own.
* **Trap #1 (eidetic's store resolution is cwd-dependent)** — in-process there
  is no subprocess ``cwd`` to pin, so ``data_dir`` is the sole anchor and it is
  mandatory. The live test proves a record lands in the anchor and **not** in
  the ambient git repo the test process is running inside.
* **Trap #2 (partial availability is reported in the payload, not the return)**
  — a *successful return* carrying a non-empty ``unavailable`` map is recorded
  as a degradation. Proven against the real coherence engine.
* **Never raise into the host** — every entry point degrades to a value plus a
  recorded transition.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from embodiment import continuity
from embodiment.continuity import common as continuity_common
from tests._package_sources import PackageSources

#: The ``embodiment/continuity/`` package, every module of it, read as one source text.
MODULE_PATH = PackageSources("continuity")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _imports_of(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module:
        return [node.module.split(".")[0]]
    return []


def _module_level_imports(path: Path) -> list[str]:
    """Imports that run at *import time*: module body, plus one level into a
    module-scope ``try``/``except`` (which is where the optional-import guard
    lives)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in tree.body:
        names.extend(_imports_of(node))
        if isinstance(node, ast.Try):
            for inner in node.body + node.orelse + node.finalbody:
                names.extend(_imports_of(inner))
            for handler in node.handlers:
                for inner in handler.body:
                    names.extend(_imports_of(inner))
    return names


def _all_imports(path: Path) -> list[str]:
    """Every import anywhere in the file, at any nesting depth."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        names.extend(_imports_of(node))
    return names


def _non_docstring_str_constants(path: Path) -> list[str]:
    """String literals that are not docstrings.

    A docstring is a bare string *expression statement*; excluding those lets
    the module document a boundary it must not encode in code.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def _imports_inside_functions(path: Path) -> list[str]:
    """Import statements nested inside a function body (i.e. lazy imports)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for inner in ast.walk(node):
                names.extend(_imports_of(inner))
    return names


# ---------------------------------------------------------------------------
# posture — what deviation d2 actually changed
# ---------------------------------------------------------------------------


class TestPosture:
    """d2: direct module-scope imports, no subprocess, no reimplementation."""

    def test_eidetic_and_coherence_are_imported_at_module_scope(self) -> None:
        """The deviation's whole content: not lazy, not a subprocess."""
        imported = _module_level_imports(MODULE_PATH)
        assert "eidetic" in imported
        assert "coherence" in imported

    def test_no_lazy_function_local_import_of_either_subsystem(self) -> None:
        """d2 chose base dependencies over the optional-extra/lazy alternative.

        A function-local import would quietly re-introduce the rejected design
        while the pyproject still paid for the dependency.
        """
        lazy = _imports_inside_functions(MODULE_PATH)
        assert "eidetic" not in lazy
        assert "coherence" not in lazy

    def test_the_subprocess_adapter_is_gone(self) -> None:
        """No subprocess family import survives the rewrite (bandit-relevant).

        AST-based, not a substring scan: the module docstring legitimately
        explains *why* the subprocess adapter was replaced.
        """
        imported = _all_imports(MODULE_PATH)
        for banned in ("subprocess", "shlex", "shutil"):
            assert banned not in imported, f"continuity.py still imports {banned}"

    def test_no_stale_nosec_suppressions_remain(self) -> None:
        """Bandit ``# nosec`` markers were for the subprocess calls that are gone."""
        source = MODULE_PATH.read_text(encoding="utf-8")
        assert "nosec" not in source

    def test_no_colleague_import_anywhere_in_continuity(self) -> None:
        assert "colleague" not in _all_imports(MODULE_PATH)

    def test_continuity_defines_no_similarity_or_embedding_helpers(self) -> None:
        """Guard the 'no store, no scoring, no embedding logic' criterion.

        Checks defined/referenced code identifiers via AST — not docstring
        prose, which legitimately names these words while explaining that
        eidetic/coherence (not this module) own them. Composing a sibling's
        own scorer is fine; *defining* one here is not.
        """
        tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
        banned = ("cosine", "embed_texts", "bm25")
        identifiers: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                identifiers.add(node.name.lower())
            elif isinstance(node, ast.Name):
                identifiers.add(node.id.lower())
            elif isinstance(node, ast.Attribute):
                identifiers.add(node.attr.lower())
        for token in banned:
            assert not any(token in ident for ident in identifiers), token

    def test_module_defines_no_store_path_layout(self) -> None:
        """Store layout belongs to eidetic; embodiment must not encode it.

        ``<repo>/.eidetic/memory`` is eidetic's private ``_STORE_SUBPATH``.
        Hardcoding it here would be exactly the "reimplement, don't compose"
        failure the acceptance criterion forbids — and would silently rot the
        day eidetic changes its layout.
        """
        for value in _non_docstring_str_constants(MODULE_PATH):
            assert ".eidetic" not in value, f"store layout hardcoded: {value!r}"

    def test_the_sibling_imports_are_guarded(self) -> None:
        """Each subsystem stays optional — now that includes *import* failure.

        A bare module-scope ``from eidetic… import`` would make a broken
        sibling install break ``import embodiment`` outright, for a host that
        never touches continuity at all.
        """
        tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
        guarded: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Try):
                for inner in node.body:
                    guarded.update(_imports_of(inner))
        assert {"eidetic", "coherence"} <= guarded

    def test_no_sibling_import_sits_outside_a_guard(self) -> None:
        unguarded: set[str] = set()
        for node in ast.parse(MODULE_PATH.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.Try):
                unguarded.update(_imports_of(node))
        assert "eidetic" not in unguarded
        assert "coherence" not in unguarded


# ---------------------------------------------------------------------------
# probe() / continuity modes
# ---------------------------------------------------------------------------


class TestProbe:
    def test_probe_is_full_when_both_subsystems_import(self) -> None:
        status = continuity.probe()
        assert status.eidetic_available is True
        assert status.coherence_available is True
        assert status.mode == continuity.FULL_CONTINUITY
        assert status.degradations == ()

    def test_probe_records_no_continuity_when_both_imports_failed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "No module named 'eidetic'")
        monkeypatch.setattr(
            continuity_common, "_COHERENCE_IMPORT_ERROR", "No module named 'coherence'"
        )

        status = continuity.probe()

        assert status.eidetic_available is False
        assert status.coherence_available is False
        assert status.mode == continuity.NO_CONTINUITY
        assert {d.code for d in status.degradations} == {continuity.CODE_IMPORT_FAILED}
        assert {d.subsystem for d in status.degradations} == {"eidetic", "coherence"}

    def test_probe_is_partial_when_only_coherence_is_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_COHERENCE_IMPORT_ERROR", "boom")

        status = continuity.probe()

        assert status.mode == continuity.PARTIAL_CONTINUITY
        assert len(status.degradations) == 1
        assert status.degradations[0].subsystem == "coherence"

    def test_probe_is_partial_when_only_eidetic_is_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "boom")

        status = continuity.probe()

        assert status.mode == continuity.PARTIAL_CONTINUITY
        assert status.degradations[0].subsystem == "eidetic"

    def test_import_error_reason_is_carried_through_to_the_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """C3: the degradation must say *why*, not merely that something failed."""
        monkeypatch.setattr(
            continuity_common, "_EIDETIC_IMPORT_ERROR", "No module named 'data_refinery'"
        )

        status = continuity.probe()

        assert "data_refinery" in status.degradations[0].reason

    def test_continuity_status_to_dict_round_trips_mode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "boom")
        monkeypatch.setattr(continuity_common, "_COHERENCE_IMPORT_ERROR", "boom")

        data = continuity.probe().to_dict()

        assert data["mode"] == continuity.NO_CONTINUITY
        assert len(data["degradations"]) == 2
        json.dumps(data)  # must not raise

    def test_availability_helpers_agree_with_probe(self) -> None:
        status = continuity.probe()
        assert continuity.eidetic_available() is status.eidetic_available
        assert continuity.coherence_available() is status.coherence_available
