"""Part 9 of the ``tests/test_memory.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from embodiment import memory as mem
from tests.test_safe_reason import MARKER, assert_no_speech


class TestTheStoreIsPrivateOnDisk:
    """Preamble lesson 7: 0600 files in 0700 directories, REGARDLESS of umask.

    Measured before this was fixed, with the real files backend and umask 0002::

        775  <data_dir>
        664  <data_dir>/<scope>__private.jsonl

    That file is what the user asked Gwen to remember, readable by every account
    on the box. ``memory.py`` contained no ``chmod`` at all; it inherited
    whatever the umask left, and a daemon does not get to choose its operator's
    umask.

    Every test here stats REAL files written by the REAL eidetic files backend.
    A fake store would prove the test's own mkdir is 0700 and nothing else.
    """

    @staticmethod
    def _modes(root: Path) -> dict[str, int]:
        return {
            str(path.relative_to(root)): stat.S_IMODE(path.stat().st_mode)
            for path in sorted(root.rglob("*"))
        }

    @pytest.fixture(params=[0o000, 0o022, 0o002], ids=["umask000", "umask022", "umask002"])
    def umask(self, request: pytest.FixtureRequest) -> Any:
        previous = os.umask(request.param)
        try:
            yield request.param
        finally:
            os.umask(previous)

    def test_the_data_dir_is_0700_whatever_the_umask(self, tmp_path: Path, umask: int) -> None:
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            assert stat.S_IMODE((tmp_path / "store").stat().st_mode) == mem.PRIVATE_DIR_MODE
        finally:
            room.close()

    def test_every_written_file_is_0600_whatever_the_umask(
        self, tmp_path: Path, umask: int
    ) -> None:
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            assert room.remember("what the user asked Gwen to remember").ok
            modes = self._modes(tmp_path / "store")
            assert modes, "the real backend wrote nothing to stat"
            assert all(mode == mem.PRIVATE_FILE_MODE for mode in modes.values()), modes
        finally:
            room.close()

    def test_a_second_write_is_still_0600(self, tmp_path: Path, umask: int) -> None:
        """The store REPLACES the file on every write; one chmod is not enough.

        Measured: the inode changes on each ``remember``, because
        data-refinery's files backend writes a temp sibling and ``os.replace``s
        it. So a file pre-created 0600 does not stay 0600, and the tightening
        has to run after every confirmed write rather than once at construction.
        """
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            assert room.remember("first").ok
            assert room.remember("second").ok
            modes = self._modes(tmp_path / "store")
            assert all(mode == mem.PRIVATE_FILE_MODE for mode in modes.values()), modes
        finally:
            room.close()

    def test_a_recall_leaves_the_store_private(self, tmp_path: Path, umask: int) -> None:
        """Recall reinforces matched records, so recall writes too."""
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            assert room.remember("the kettle is boiling").ok
            assert room.recall("kettle", deadline=10.0).ok
            modes = self._modes(tmp_path / "store")
            assert all(mode == mem.PRIVATE_FILE_MODE for mode in modes.values()), modes
        finally:
            room.close()

    def test_a_pre_existing_loose_dir_is_tightened(self, tmp_path: Path) -> None:
        loose = tmp_path / "store"
        loose.mkdir(mode=0o777)
        os.chmod(loose, 0o777)

        room = mem.RoomMemory(loose, scope="probe")
        try:
            assert stat.S_IMODE(loose.stat().st_mode) == mem.PRIVATE_DIR_MODE
        finally:
            room.close()

    def test_pre_existing_loose_files_are_tightened_at_construction(self, tmp_path: Path) -> None:
        loose = tmp_path / "store"
        loose.mkdir()
        planted = loose / "probe__private.jsonl"
        planted.write_text("{}\n", encoding="utf-8")
        os.chmod(planted, 0o666)

        room = mem.RoomMemory(loose, scope="probe")
        try:
            assert stat.S_IMODE(planted.stat().st_mode) == mem.PRIVATE_FILE_MODE
        finally:
            room.close()

    def test_a_tightening_failure_is_recorded_not_raised(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*args: Any, **kwargs: Any) -> None:
            raise PermissionError("not allowed")

        monkeypatch.setattr(mem.os, "chmod", refuse)
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            codes = {d.code for d in room.abandoned}
            assert mem.CODE_PERMISSIONS in codes
        finally:
            room.close()

    def test_a_repeating_failure_records_a_transition_not_a_flood(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """C3 says record the TRANSITION; a record per write would evict the ledger."""
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            room.drain_abandoned()

            def refuse(*args: Any, **kwargs: Any) -> None:
                raise PermissionError("not allowed")

            monkeypatch.setattr(mem.os, "chmod", refuse)
            monkeypatch.setattr(mem.os, "fchmod", refuse)
            for _ in range(5):
                room.remember(f"line {_}")

            drained = room.drain_abandoned()
            permission_records = [d for d in drained.records if d.code == mem.CODE_PERMISSIONS]
            assert len(permission_records) == 1
            assert room.store_permission_failures >= 5
        finally:
            room.close()

    def test_an_unwritable_parent_degrades_rather_than_raising(self, tmp_path: Path) -> None:
        blocked = tmp_path / "blocked"
        blocked.mkdir(mode=0o500)
        try:
            room = mem.RoomMemory(blocked / "store", scope="probe")
            try:
                assert mem.CODE_PERMISSIONS in {d.code for d in room.abandoned}
            finally:
                room.close()
        finally:
            os.chmod(blocked, 0o700)

    def test_the_modes_are_the_same_constants_the_daemon_state_uses(self) -> None:
        """One code path in spirit: t4 and this module agree on what private means."""
        from embodiment.daemon import state

        assert mem.PRIVATE_DIR_MODE == state._PRIVATE_DIR_MODE == 0o700
        assert mem.PRIVATE_FILE_MODE == state._PRIVATE_FILE_MODE == 0o600

    def test_no_group_or_other_bit_survives_on_any_path(self, tmp_path: Path, umask: int) -> None:
        """Stated as bits rather than as a number, which is the actual promise."""
        room = mem.RoomMemory(tmp_path / "store", scope="probe")
        try:
            assert room.remember("a heard line").ok
            for path in [tmp_path / "store", *(tmp_path / "store").rglob("*")]:
                mode = stat.S_IMODE(path.stat().st_mode)
                assert not mode & 0o077, f"{path}: {oct(mode)}"
        finally:
            room.close()


class TestTheTightenerStaysInsideItsStore:
    """A privacy routine must not act outside its own directory.

    Measured before the fix: a planted ``store/evil.jsonl -> ../victim.txt``
    (0644) came back **0600** after one ``remember`` + ``recall``. It only ever
    tightens and planting needs the same uid, so this is not a privilege
    escalation — but chmod-ing arbitrary files the user owns is a way to break
    a system (a file another service must read), and "tighten my store" must
    mean *my store*.

    ``Path.rglob`` does not descend symlinked directories on 3.12, so the file
    symlink was the whole exposure; both are tested anyway, because that is a
    property of the walker and walkers get replaced.
    """

    @staticmethod
    def _plant(root: Path) -> tuple[Path, Path, Path]:
        victim = root / "victim.txt"
        victim.write_text("not ours", encoding="utf-8")
        os.chmod(victim, 0o644)
        victim_dir = root / "victimdir"
        victim_dir.mkdir()
        inner = victim_dir / "secret.txt"
        inner.write_text("also not ours", encoding="utf-8")
        os.chmod(victim_dir, 0o755)
        os.chmod(inner, 0o644)

        store = root / "store"
        store.mkdir()
        os.symlink(victim, store / "evil.jsonl")
        os.symlink(victim_dir, store / "evildir")
        return victim, victim_dir, inner

    def test_a_symlinked_file_inside_the_store_is_never_chmodded(self, tmp_path: Path) -> None:
        victim, _, _ = self._plant(tmp_path)
        room = mem.RoomMemory(tmp_path / "store", scope="p")
        try:
            assert room.remember("a heard line").ok
            # The recall's OUTCOME is not asserted: the planted symlink is
            # named ``evil.jsonl``, and the backend's own ``*.jsonl`` glob then
            # tries to parse the victim as a record and degrades. That is
            # data-refinery's behaviour on a store someone has tampered with,
            # not this module's, and the question here is only whether the
            # victim's mode moved.
            room.recall("heard", deadline=10.0)
            assert stat.S_IMODE(victim.stat().st_mode) == 0o644
        finally:
            room.close()

    def test_a_symlinked_directory_inside_the_store_is_never_entered(self, tmp_path: Path) -> None:
        _, victim_dir, inner = self._plant(tmp_path)
        room = mem.RoomMemory(tmp_path / "store", scope="p")
        try:
            assert room.remember("a heard line").ok
            assert stat.S_IMODE(victim_dir.stat().st_mode) == 0o755
            assert stat.S_IMODE(inner.stat().st_mode) == 0o644
        finally:
            room.close()

    def test_a_skipped_symlink_is_counted_and_recorded_once(self, tmp_path: Path) -> None:
        """A symlink inside a private store is itself worth a record."""
        self._plant(tmp_path)
        room = mem.RoomMemory(tmp_path / "store", scope="p")
        try:
            assert room.store_symlinks_skipped >= 1
            codes = [d.code for d in room.abandoned if d.code == mem.CODE_STORE_SYMLINK]
            assert len(codes) == 1, "a symlink record per entry would flood the ledger"

            room.drain_abandoned()
            room.remember("another line")
            assert not [d for d in room.abandoned if d.code == mem.CODE_STORE_SYMLINK]
        finally:
            room.close()

    def test_the_symlink_record_carries_no_path_text(self, tmp_path: Path) -> None:
        """A store path can embed a record id; a count is what is needed."""
        self._plant(tmp_path)
        os.symlink(tmp_path / "victim.txt", tmp_path / "store" / f"{MARKER}.jsonl")
        room = mem.RoomMemory(tmp_path / "store", scope="p")
        try:
            assert_no_speech(MARKER, room.abandoned)
        finally:
            room.close()

    def test_the_real_store_file_is_still_tightened_alongside_a_symlink(
        self, tmp_path: Path
    ) -> None:
        """Skipping must not become "give up on the whole directory"."""
        self._plant(tmp_path)
        room = mem.RoomMemory(tmp_path / "store", scope="p")
        try:
            assert room.remember("a heard line").ok
            real = tmp_path / "store" / "p__private.jsonl"
            assert real.is_file()
            assert stat.S_IMODE(real.stat().st_mode) == mem.PRIVATE_FILE_MODE
        finally:
            room.close()
