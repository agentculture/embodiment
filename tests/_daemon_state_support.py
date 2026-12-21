"""Shared helpers for the ``test_daemon_state`` parts (moved from ``test_daemon_state.py``)."""

from __future__ import annotations

import os
import tempfile

import pytest

from embodiment.daemon.state import STATE_DIR_ENV_VAR


@pytest.fixture(autouse=True)
def _clean_state_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test inherits a state-dir env var from the outer environment."""
    monkeypatch.delenv(STATE_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)


@pytest.fixture
def _isolated_tempdir(tmp_path, monkeypatch):
    """Redirect ``tempfile.gettempdir()`` to a per-test directory.

    Required by every test that can reach the deterministic fallback
    (``resolve_fallback_state_dir``/``_bootstrap_fallback_dir``): that name is
    now per-uid, not per-process, so leaving it pointed at the real ``/tmp``
    would let parallel ``pytest -n auto`` workers collide on one directory.
    """
    fake = tmp_path / "faketmp"
    fake.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(fake))
    return fake


# ── round 3, fix 1 (the important one): no-persistence-anywhere never raises ─


@pytest.fixture
def _unwritable_tempdir(tmp_path, monkeypatch):
    """Point ``tempfile.gettempdir()`` at a path that cannot be created.

    A merely-nonexistent path is not enough on its own: ``Path.mkdir(parents=
    True)`` (what ``_ensure_private_dir`` uses for the deterministic fallback)
    would silently create it. This points at a nonexistent CHILD of a
    directory with no write permission, so neither the deterministic fallback
    (``_ensure_private_dir``) nor the last-resort ``tempfile.mkdtemp()`` (which
    does not create missing parents at all) can create anything there — the
    "system temp directory is missing or unwritable" case from the module
    docstring.
    """
    base = tmp_path / "unwritable-base"
    base.mkdir()
    os.chmod(base, 0o500)
    fake = base / "does-not-exist"
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(fake))
    try:
        yield fake
    finally:
        os.chmod(base, 0o700)  # let pytest's tmp_path cleanup remove it
