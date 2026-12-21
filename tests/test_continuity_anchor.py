"""Part 2 of the ``tests/test_continuity.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from embodiment import continuity
from embodiment.continuity import common as continuity_common
from tests import _continuity_support
from tests._continuity_support import (
    _record,
)

clean_store_env = _continuity_support.clean_store_env

# ---------------------------------------------------------------------------
# TRAP #1 — eidetic's store resolution is cwd-dependent
# ---------------------------------------------------------------------------


class TestTrapOneStorageAnchor:
    """In-process there is no subprocess cwd, so ``data_dir`` is the sole anchor.

    Over the CLI, ``repo_path`` pinned the child's ``cwd`` so eidetic's
    ``git rev-parse --show-toplevel`` probe resolved against a directory this
    adapter chose. In-process that lever does not exist: the probe reads the
    *host process's* ``os.getcwd()``. The only remaining honest anchor is
    eidetic's own ``EIDETIC_DATA_DIR`` override, which short-circuits
    ``_resolve_write_dir`` before the git probe runs at all.
    """

    def test_remember_without_data_dir_degrades_before_doing_anything(
        self, clean_store_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _explode(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("eidetic must not be reached without a storage anchor")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", _explode)

        outcome = continuity.remember(_record())

        assert outcome.ok is False
        assert outcome.record_id is None
        assert outcome.degradation is not None
        assert outcome.degradation.subsystem == "eidetic"
        assert outcome.degradation.stage == "remember"
        assert outcome.degradation.code == continuity.CODE_NO_STORAGE_ANCHOR

    def test_recall_without_data_dir_degrades_before_doing_anything(
        self, clean_store_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _explode(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("eidetic must not be reached without a storage anchor")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", _explode)

        outcome = continuity.recall("hello")

        assert outcome.ok is False
        assert outcome.records == []
        assert outcome.degradation is not None
        assert outcome.degradation.code == continuity.CODE_NO_STORAGE_ANCHOR

    def test_missing_anchor_never_mutates_the_host_environment(self, clean_store_env: None) -> None:
        continuity.remember(_record())
        assert "EIDETIC_DATA_DIR" not in os.environ
        assert "DR_DATA_DIR" not in os.environ

    def test_the_anchor_check_runs_before_the_import_check(
        self, clean_store_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Anchor-first is deliberate: it is the safety-critical refusal, and it
        must fire identically whether or not eidetic happens to be installed."""
        monkeypatch.setattr(continuity_common, "_EIDETIC_IMPORT_ERROR", "boom")

        outcome = continuity.remember(_record())

        assert outcome.degradation.code == continuity.CODE_NO_STORAGE_ANCHOR

    def test_remember_writes_to_the_anchor_and_not_the_ambient_repo(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """THE trap-#1 acceptance criterion, run against the real eidetic.

        This test process runs with its cwd inside a git repo, so an unanchored
        *public* record would land in ``<repo-root>/.eidetic/memory`` — committed,
        team-shared, and wrong. Assert it landed in the anchor instead, and that
        eidetic's own resolver agrees under the pin.

        The ambient check is "this repo's store is BYTE-UNCHANGED", not "this
        repo has no store". It used to be the latter, which quietly assumed the
        repo would never carry a committed ``.eidetic/`` of its own — an
        assumption this repo's own memory discipline breaks on purpose (a plain
        ``/remember`` here is public, and public-in-repo is committed and
        mesh-shared by design). The moment the first record landed, the trap
        test failed for a reason that had nothing to do with the trap. Comparing
        content is also strictly stronger: a leak into an *existing* store would
        have slipped past an existence check anyway.
        """
        from eidetic.memory.backend import _resolve_write_dir

        store = tmp_path / "store"
        repo_root = Path(__file__).resolve().parents[1]
        ambient = repo_root / ".eidetic"

        def ambient_state() -> dict[str, str]:
            if not ambient.exists():
                return {}
            return {
                str(p.relative_to(ambient)): p.read_text(encoding="utf-8", errors="replace")
                for p in sorted(ambient.rglob("*"))
                if p.is_file()
            }

        before = ambient_state()

        # Precondition: unanchored, eidetic really would write into this repo.
        assert str(repo_root) in _resolve_write_dir("public")

        outcome = continuity.remember(_record(id="anchored-1"), data_dir=store)

        assert outcome.ok is True
        assert outcome.record_id == "anchored-1"
        written = sorted(p for p in store.rglob("*") if p.is_file())
        assert written, "record did not land in the anchor"
        assert "anchored-1" in written[0].read_text(encoding="utf-8")

        after = ambient_state()
        assert after == before, "the anchored write leaked into this repo's own store"
        assert not any("anchored-1" in text for text in after.values())

    def test_the_pin_is_active_for_the_whole_call(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Proves the pin is not merely computed — it is in force when eidetic looks."""
        seen: dict[str, Any] = {}

        class _Recording:
            def upsert(self, record: Any) -> None:
                from eidetic.memory.backend import _resolve_write_dir

                seen["env"] = os.environ.get("EIDETIC_DATA_DIR")
                seen["resolved_public"] = _resolve_write_dir("public")
                seen["resolved_private"] = _resolve_write_dir("private")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Recording())

        continuity.remember(_record(), data_dir=tmp_path)

        assert seen["env"] == str(tmp_path)
        # Both visibilities collapse onto the anchor: the git probe never runs.
        assert seen["resolved_public"] == str(tmp_path)
        assert seen["resolved_private"] == str(tmp_path)

    def test_a_relative_data_dir_is_pinned_absolutely_in_remember(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A relative ``data_dir`` must not leave the pin cwd-dependent.

        ``_usable_anchor`` resolves a relative path to an absolute one for
        exactly this reason (see its docstring); the pin has to receive that
        resolved anchor, not the original relative string, or the ambiguity
        the anchor exists to remove comes right back in through
        ``_pinned_store``.
        """
        seen: dict[str, Any] = {}

        class _Recording:
            def upsert(self, record: Any) -> None:
                seen["env"] = os.environ.get("EIDETIC_DATA_DIR")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Recording())

        relative = os.path.relpath(tmp_path / "store", os.getcwd())
        expected = str(Path(relative).expanduser().resolve())

        continuity.remember(_record(), data_dir=relative)

        assert seen["env"] == expected
        assert Path(seen["env"]).is_absolute()
        assert seen["env"] != relative

    def test_a_relative_data_dir_is_pinned_absolutely_in_recall(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        class _Empty:
            def search(self, *args: Any, **kwargs: Any) -> list[Any]:
                seen["env"] = os.environ.get("EIDETIC_DATA_DIR")
                return []

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Empty())

        relative = os.path.relpath(tmp_path / "store", os.getcwd())
        expected = str(Path(relative).expanduser().resolve())

        continuity.recall("anything", data_dir=relative)

        assert seen["env"] == expected
        assert Path(seen["env"]).is_absolute()
        assert seen["env"] != relative

    def test_a_tilde_prefixed_data_dir_is_expanded_in_remember(
        self, clean_store_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``~`` must be expanded, not handed to eidetic as a literal directory
        name — the same normalisation gap as the relative-path case above, just
        on the expansion half of ``_usable_anchor`` rather than the resolution
        half."""
        seen: dict[str, Any] = {}

        class _Recording:
            def upsert(self, record: Any) -> None:
                seen["env"] = os.environ.get("EIDETIC_DATA_DIR")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Recording())

        tilde_path = "~/embodiment-test-anchor-does-not-exist"
        expected = str(Path(tilde_path).expanduser().resolve())

        continuity.remember(_record(), data_dir=tilde_path)

        assert seen["env"] == expected
        assert "~" not in seen["env"]

    def test_a_tilde_prefixed_data_dir_is_expanded_in_recall(
        self, clean_store_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        class _Empty:
            def search(self, *args: Any, **kwargs: Any) -> list[Any]:
                seen["env"] = os.environ.get("EIDETIC_DATA_DIR")
                return []

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Empty())

        tilde_path = "~/embodiment-test-anchor-does-not-exist"
        expected = str(Path(tilde_path).expanduser().resolve())

        continuity.recall("anything", data_dir=tilde_path)

        assert seen["env"] == expected
        assert "~" not in seen["env"]

    def test_the_pin_is_restored_after_the_call(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        """In-process the pin mutates ``os.environ`` — it must not leak.

        eidetic's own ``_bridge_env`` additionally writes ``DR_DATA_DIR`` and
        never restores it. Over a subprocess boundary that leak was invisible;
        in-process it would outlive the call, so it is restored here too.
        """
        continuity.remember(_record(), data_dir=tmp_path)

        assert "EIDETIC_DATA_DIR" not in os.environ
        assert "DR_DATA_DIR" not in os.environ

    def test_a_pre_existing_pin_is_restored_exactly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EIDETIC_DATA_DIR", "/host/choice")
        monkeypatch.setenv("DR_DATA_DIR", "/host/dr-choice")

        continuity.remember(_record(), data_dir=tmp_path / "store")

        assert os.environ["EIDETIC_DATA_DIR"] == "/host/choice"
        assert os.environ["DR_DATA_DIR"] == "/host/dr-choice"

    def test_the_pin_is_restored_even_when_eidetic_raises(
        self, clean_store_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Exploding:
            def upsert(self, record: Any) -> None:
                raise RuntimeError("store on fire")

        monkeypatch.setattr(continuity_common, "_eidetic_get_backend", lambda *a, **k: _Exploding())

        outcome = continuity.remember(_record(), data_dir=tmp_path)

        assert outcome.ok is False
        assert "EIDETIC_DATA_DIR" not in os.environ

    def test_recall_reads_from_the_anchor_only(self, clean_store_env: None, tmp_path: Path) -> None:
        store = tmp_path / "store"
        continuity.remember(_record(id="r1", text="iceland is cold"), data_dir=store)

        outcome = continuity.recall("iceland", data_dir=store, mode="exact")

        assert outcome.ok is True
        assert [r["id"] for r in outcome.records] == ["r1"]

    def test_recall_against_an_empty_anchor_returns_no_records(
        self, clean_store_env: None, tmp_path: Path
    ) -> None:
        outcome = continuity.recall("anything", data_dir=tmp_path / "empty", mode="exact")

        assert outcome.ok is True
        assert outcome.records == []
        assert outcome.degradation is None
