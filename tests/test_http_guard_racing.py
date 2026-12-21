"""Part of the `test_http_guard` tests (split by theme; helpers in `_http_guard_support`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from embodiment.http import access as a
from embodiment.http import guard as g
from embodiment.http.guard import secret_write
from tests._http_guard_support import MARKER_SECRET, PUBLIC, make_guard, public


class TestTwoDaemonsRacingTheFirstStart:
    """Found by the attack script after round 3, not by review.

    The original create was ``O_CREAT|O_EXCL`` then write, which leaves the
    file **existing and empty** for the length of one syscall. A second daemon
    in that window read nothing usable and replaced it — so the first daemon
    served a secret that was no longer on disk and every client re-reading the
    file was refused. 24 concurrent callers produced 4 different secrets.

    The fix publishes the complete file with ``os.link``, so a racer sees
    either no file or a whole one. The probe that "passed" in round 1 is the
    warning here: a concurrency test that passes proves a window is narrow,
    never that it is closed.
    """

    @staticmethod
    def _race(state: Path, callers: int) -> list[str]:
        import threading

        seen: list[str] = []
        lock = threading.Lock()
        start = threading.Barrier(callers)

        def grab() -> None:
            start.wait(10)
            result = g.load_or_create_install_secret(state)
            with lock:
                seen.append(result.secret)

        threads = [threading.Thread(target=grab) for _ in range(callers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        return seen

    def test_every_racing_caller_gets_the_same_secret(self, tmp_path: Path) -> None:
        seen = self._race(tmp_path / "state", 24)
        assert len(seen) == 24
        assert len(set(seen)) == 1, f"{len(set(seen))} different secrets"

    def test_the_secret_on_disk_is_the_one_they_all_hold(self, tmp_path: Path) -> None:
        state = tmp_path / "state"
        seen = self._race(state, 24)
        on_disk = (state / g.INSTALL_SECRET_FILENAME).read_text(encoding="utf-8").strip()
        assert set(seen) == {on_disk}

    def test_the_race_leaves_no_temporary_files_behind(self, tmp_path: Path) -> None:
        state = tmp_path / "state"
        self._race(state, 24)
        leftovers = [p.name for p in state.iterdir() if p.name != g.INSTALL_SECRET_FILENAME]
        assert leftovers == []

    def test_exactly_one_caller_reports_creating_it(self, tmp_path: Path) -> None:
        """Losers report ``created=False``: a host reading the ledger sees one
        creation, not twenty-four."""
        import threading

        state = tmp_path / "state"
        results: list[g.InstallSecret] = []
        lock = threading.Lock()
        start = threading.Barrier(16)

        def grab() -> None:
            start.wait(10)
            result = g.load_or_create_install_secret(state)
            with lock:
                results.append(result)

        threads = [threading.Thread(target=grab) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert len([r for r in results if r.created]) == 1
        assert all(r.persisted for r in results)

    def test_the_published_file_is_never_observed_empty(self, tmp_path: Path) -> None:
        """A watcher polling the path must never catch it mid-write."""
        import threading

        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        path = state / g.INSTALL_SECRET_FILENAME
        empty_sightings: list[int] = []
        stop = threading.Event()

        def watch() -> None:
            while not stop.is_set():
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size < g.MIN_SECRET_CHARS:
                    empty_sightings.append(size)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            for _ in range(40):
                g.load_or_create_install_secret(state)
                path.unlink(missing_ok=True)
        finally:
            stop.set()
            watcher.join(5)
        assert empty_sightings == []

    def test_a_truncated_secret_file_is_replaced_and_everyone_converges(
        self, tmp_path: Path
    ) -> None:
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        (state / g.INSTALL_SECRET_FILENAME).write_text("frag", encoding="utf-8")
        seen = self._race(state, 12)
        on_disk = (state / g.INSTALL_SECRET_FILENAME).read_text(encoding="utf-8").strip()
        assert len(set(seen)) == 1
        assert set(seen) == {on_disk}
        assert on_disk != "frag"


class TestTheRepairLock:
    """The lock that makes a corrupt-file repair single-winner must not be a
    way to wedge a start.

    A daemon killed mid-repair leaves the lock behind. The next start waits
    :data:`REPAIR_WAIT_S` for a repair that will never come, steals the lock
    and does the work itself — so a crash costs one bounded wait, not a
    daemon that never comes up.
    """

    def test_a_stale_lock_is_stolen_and_the_secret_is_still_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(secret_write, "REPAIR_WAIT_S", 0.05)
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        (state / g.INSTALL_SECRET_FILENAME).write_text("frag", encoding="utf-8")
        stale = state / (g.INSTALL_SECRET_FILENAME + g.LOCK_SUFFIX)
        stale.write_text("", encoding="utf-8")

        result = g.load_or_create_install_secret(state)

        assert result.persisted is True
        assert len(result.secret) >= 32
        assert (state / g.INSTALL_SECRET_FILENAME).read_text(encoding="utf-8").strip() == (
            result.secret
        )

    def test_a_successful_repair_leaves_no_lock_behind(self, tmp_path: Path) -> None:
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        (state / g.INSTALL_SECRET_FILENAME).write_text("frag", encoding="utf-8")
        g.load_or_create_install_secret(state)
        assert not (state / (g.INSTALL_SECRET_FILENAME + g.LOCK_SUFFIX)).exists()

    def test_the_wait_is_bounded_rather_than_indefinite(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import time as _time

        monkeypatch.setattr(secret_write, "REPAIR_WAIT_S", 0.05)
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        (state / g.INSTALL_SECRET_FILENAME).write_text("frag", encoding="utf-8")
        (state / (g.INSTALL_SECRET_FILENAME + g.LOCK_SUFFIX)).write_text("", encoding="utf-8")
        started = _time.monotonic()
        g.load_or_create_install_secret(state)
        assert _time.monotonic() - started < 2.0

    def test_the_lock_is_never_followed_if_it_is_a_symlink(self, tmp_path: Path) -> None:
        """A planted symlink at the lock path must not become a write elsewhere."""
        target = tmp_path / "planted"
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        (state / g.INSTALL_SECRET_FILENAME).write_text("frag", encoding="utf-8")
        (state / (g.INSTALL_SECRET_FILENAME + g.LOCK_SUFFIX)).symlink_to(target)
        result = g.load_or_create_install_secret(state)
        assert not target.exists()
        assert result.secret


class TestAccessUnsetIsTodaysGuard:
    """Criterion 2: no verifier injected is exactly the pre-t7 guard."""

    def test_the_env_unset_yields_no_verifier(self) -> None:
        assert a.verifier_from_env({}) is None

    def test_a_valid_token_without_the_secret_is_refused_for_the_secret_as_today(self) -> None:
        guard = make_guard(public_hostname=PUBLIC, assertion_verifier=a.verifier_from_env({}))
        decision = guard.check("GET", "/api/events", public())
        assert decision.allowed is False
        assert decision.code == g.REFUSED_SECRET_CODE
        assert decision.status == 401

    def test_with_the_secret_the_public_host_is_still_refused_by_the_missing_verifier(
        self,
    ) -> None:
        guard = make_guard(public_hostname=PUBLIC)
        decision = guard.check(
            "GET", "/api/events", public(Authorization=f"Bearer {MARKER_SECRET}")
        )
        assert decision.allowed is False
        assert decision.code == g.ACCESS_VERIFIER_MISSING_CODE
        assert decision.status == 401
