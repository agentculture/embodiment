"""The review of pull request 133 (2026-12-15), finding S3: set a file aside only when it was
read and is damaged or of another version; any other read error reports unavailable for that
read, moves nothing and is counted; an earlier set-aside file is never overwritten.

The read error is made by failing ``Path.read_text`` for the one file (too many open files),
the kind of passing error the review names.
"""

from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

from embodiment.arrivals import store as st
from embodiment.push import _files as files_module
from embodiment.push import keys as keys_module
from embodiment.push.keys import VapidKeys
from embodiment.push.subscriptions import SubscriptionStore
from tests.test_push import subscription

UNREADABLE = ".unreadable"
PLAIN_FILE = "f.json"


class Failing:
    """Fails every ``read_text`` of the paths in :attr:`paths` while :attr:`on` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths: set[Path] = set()
        self.on = True
        real = Path.read_text

        def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
            if self.on and path in self.paths:
                raise OSError(errno.EMFILE, "Too many open files")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)


@pytest.fixture
def failing(monkeypatch: pytest.MonkeyPatch) -> Iterator[Failing]:
    yield Failing(monkeypatch)


def _aside(path: Path) -> list[Path]:
    return sorted(p for p in path.parent.iterdir() if p.name.startswith(path.name + UNREADABLE))


# ── the arrivals store ─────────────────────────────────────────────────────────────


def _store_with_one(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / st.ARRIVALS_NAME
    added = st.ArrivalStore(path).add("e1", st.URGENT, "workflow", "built", 1_800_000_000.0)
    assert added.ok
    return path, path.read_text(encoding="utf-8")


class TestTheArrivalsStoreOnAPassingReadError:
    def test_nothing_is_moved(self, tmp_path: Path, failing: Failing) -> None:
        path, _before = _store_with_one(tmp_path)
        failing.paths.add(path)
        st.ArrivalStore(path).list()
        assert _aside(path) == []
        assert path.exists()

    def test_the_file_is_unchanged(self, tmp_path: Path, failing: Failing) -> None:
        path, before = _store_with_one(tmp_path)
        failing.paths.add(path)
        st.ArrivalStore(path).list()
        failing.on = False
        assert path.read_text(encoding="utf-8") == before

    def test_an_add_saves_nothing_over_the_good_file(
        self, tmp_path: Path, failing: Failing
    ) -> None:
        path, before = _store_with_one(tmp_path)
        failing.paths.add(path)
        added = st.ArrivalStore(path).add("e2", st.NORMAL, "workflow", "x", 1_800_000_000.0)
        failing.on = False
        assert added.status == st.SAVE_FAILED
        assert path.read_text(encoding="utf-8") == before

    def test_the_read_reports_unavailable_and_is_counted(
        self, tmp_path: Path, failing: Failing
    ) -> None:
        path, _before = _store_with_one(tmp_path)
        failing.paths.add(path)
        status = st.ArrivalStore(path).status()
        assert status["available"] is False
        assert status["read_failures"] == 1
        assert status["unreadable"] == 0

    def test_the_next_read_after_it_clears_sees_the_arrival(
        self, tmp_path: Path, failing: Failing
    ) -> None:
        path, _before = _store_with_one(tmp_path)
        failing.paths.add(path)
        store = st.ArrivalStore(path)
        assert store.list() == []
        failing.on = False
        assert [a["arrival_id"] for a in store.list()] == [st.relay_key("e1")]


class TestTheArrivalsStoreSetsADamagedFileAside:
    def test_a_damaged_file_is_set_aside(self, tmp_path: Path) -> None:
        path = tmp_path / st.ARRIVALS_NAME
        path.write_text("{not json", encoding="utf-8")
        st.ArrivalStore(path).list()
        assert [p.read_text(encoding="utf-8") for p in _aside(path)] == ["{not json"]

    def test_a_second_set_aside_never_overwrites_the_first(self, tmp_path: Path) -> None:
        path = tmp_path / st.ARRIVALS_NAME
        path.write_text("{first", encoding="utf-8")
        st.ArrivalStore(path).list()
        path.write_text(json.dumps({"version": 99}), encoding="utf-8")
        st.ArrivalStore(path).list()
        kept = sorted(p.read_text(encoding="utf-8") for p in _aside(path))
        assert kept == sorted(["{first", json.dumps({"version": 99})])


# ── the push files ─────────────────────────────────────────────────────────────────


class TestThePushFiles:
    def test_a_passing_read_error_moves_nothing(self, tmp_path: Path, failing: Failing) -> None:
        path = tmp_path / PLAIN_FILE
        assert files_module.write_versioned(path, 1, "k", "v")
        failing.paths.add(path)
        with pytest.raises(files_module.FileUnavailable):
            files_module.read_versioned(path, 1, "k")
        assert _aside(path) == []

    def test_a_damaged_file_is_set_aside(self, tmp_path: Path) -> None:
        path = tmp_path / PLAIN_FILE
        path.write_text("{bad", encoding="utf-8")
        assert files_module.read_versioned(path, 1, "k") == (None, True)
        assert len(_aside(path)) == 1

    def test_a_second_set_aside_never_overwrites_the_first(self, tmp_path: Path) -> None:
        path = tmp_path / PLAIN_FILE
        path.write_text("{one", encoding="utf-8")
        files_module.read_versioned(path, 1, "k")
        path.write_text("{two", encoding="utf-8")
        files_module.read_versioned(path, 1, "k")
        kept = sorted(p.read_text(encoding="utf-8") for p in _aside(path))
        assert kept == ["{one", "{two"]

    def test_the_key_is_not_made_again_on_a_passing_read_error(
        self, tmp_path: Path, failing: Failing
    ) -> None:
        path = tmp_path / keys_module.VAPID_NAME
        first = VapidKeys(path)
        before = path.read_text(encoding="utf-8")
        failing.paths.add(path)
        keys = VapidKeys(path)
        failing.on = False
        assert keys.ok is False
        assert keys.regenerated is False
        assert keys.read_failures == 1
        assert path.read_text(encoding="utf-8") == before
        assert VapidKeys(path).public_key() == first.public_key()

    def test_a_subscription_is_not_saved_over_an_unread_file(
        self, tmp_path: Path, failing: Failing
    ) -> None:
        path = tmp_path / "subs.json"
        assert SubscriptionStore(path).add(subscription("a")).ok
        before = path.read_text(encoding="utf-8")
        failing.paths.add(path)
        store = SubscriptionStore(path)
        added = store.add(subscription("b"))
        failing.on = False
        assert added.ok is False
        assert store.read_failures == 1
        assert path.read_text(encoding="utf-8") == before
        assert len(store.all()) == 1
