"""Private-store hardening of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from typing import Optional

from embodiment.continuity import Degradation
from embodiment.memory_codes import (
    CODE_PERMISSIONS,
    CODE_STORE_NOT_REGULAR,
    CODE_STORE_ROOT_SYMLINK,
    CODE_STORE_SCAN_CAPPED,
    CODE_STORE_SYMLINK,
)
from embodiment.memory_common import (
    _SCOPE_TMP_SUFFIX,
    _SCOPE_VISIBILITIES,
    MAX_TIGHTEN_ENTRIES,
    PRIVATE_DIR_MODE,
    PRIVATE_FILE_MODE,
)
from embodiment.memory_helpers import _degradation


class _RoomStore:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    # -- privacy on disk ----------------------------------------------------

    def _ensure_private_store(self) -> None:
        r"""Create the store 0700, tighten a looser one, and sweep its files once.

        Preamble lesson 7. Measured before this existed, with the real files
        backend and umask ``0002``: the data dir was ``775`` and the record
        file ``664`` — what the user asked Gwen to remember, readable by every
        account on the box.

        The **directory** mode is the load-bearing control, and that is worth
        stating rather than leaving to inference. data-refinery's files backend
        writes a temp *sibling* and ``os.replace``\ s it into place, so every
        byte of a record — temp and final alike — lives inside this directory
        and never transits anywhere else. At 0700 no other account can traverse
        in, whatever a file inside happens to be chmodded to at that instant.

        The full sweep runs **here and nowhere else**: it is the one moment
        that is not on a spoken turn's path.
        """
        self._tighten_dir()
        self._sweep_store()

    def _tighten_dir(self) -> None:
        """Create the store if absent and make it 0700. Never raises.

        ``lstat`` before anything else: a symlink at the store path is refused
        outright rather than created through, chmodded through, or written
        through. ``mkdir`` on an existing symlink-to-a-directory succeeds
        silently with ``exist_ok=True``, and ``Path.stat`` follows it, so
        neither of those would have noticed.
        """
        try:
            info: Optional[os.stat_result] = self._data_dir.lstat()
        except FileNotFoundError:
            info = None
        except OSError as exc:
            self._record_permission_failure("could not inspect the store path", exc)
            return

        if info is not None and stat.S_ISLNK(info.st_mode):
            self._note_root_symlink()
            return

        try:
            if info is None:
                self._data_dir.mkdir(parents=True, exist_ok=True)
            if stat.S_IMODE(self._data_dir.lstat().st_mode) != PRIVATE_DIR_MODE:
                os.chmod(self._data_dir, PRIVATE_DIR_MODE, follow_symlinks=True)
        except OSError as exc:
            self._record_permission_failure("could not make the store directory private", exc)

    def _scope_paths(self, scope: Optional[str] = None) -> tuple[Path, ...]:
        r"""The files an operation in THIS scope could have created.

        Derived the way ``data_refinery.store.backends.files`` derives them —
        ``_scope_file`` is ``<name with / and \ replaced by _>__<visibility>``
        plus ``.jsonl``, and ``_atomic_write`` adds a ``.tmp`` sibling — rather
        than guessed with a glob. A glob would be a second, drifting copy of
        the backend's naming rule, and it would have to enumerate the directory
        to evaluate, which is the cost this exists to avoid.

        Four paths, whatever the store holds: this is the O(1) that keeps
        tightening off the spoken-turn path's growth curve.
        """
        safe = (scope if scope is not None else self._scope).replace("/", "_").replace("\\", "_")
        names: list[str] = []
        for visibility in _SCOPE_VISIBILITIES:
            base = f"{safe}__{visibility}.jsonl"
            names.append(base)
            names.append(base + _SCOPE_TMP_SUFFIX)
        return tuple(self._data_dir / name for name in names)

    def _tighten_scope(self, scope: Optional[str] = None) -> None:
        """Tighten exactly what this operation could have created. Never raises.

        Called after every confirmed store operation, and **constant cost**.
        It used to be a full ``rglob`` of the store: measured at 0.59 ms with
        30 records and 14.52 ms once 3000 unrelated files sat in the directory
        — a linear walk on the spoken-turn path, scaling with whatever happens
        to accumulate there rather than with anything this module owns.

        Another scope's file is deliberately left alone. It is that scope's
        ``RoomMemory`` that will tighten it, and the construction sweep catches
        it for a store this object opened.
        """
        dir_fd = self._open_store()
        if dir_fd is None:
            return
        try:
            for path in self._scope_paths(scope):
                self._tighten_entry(dir_fd, path.name)
        finally:
            self._close_store(dir_fd)

    def _sweep_store(self) -> None:
        """Tighten every regular file in the store, once, bounded. Never raises.

        Construction only. Bounded at :data:`MAX_TIGHTEN_ENTRIES` because a
        directory with more entries than that is not a store this module made,
        and a startup that walks it is a stall nobody asked for. Stopping early
        is recorded rather than silent: the files past the cap are exactly the
        ones still readable.
        """
        dir_fd = self._open_store()
        if dir_fd is None:
            return
        try:
            names = os.listdir(self._data_dir)
        except OSError as exc:
            self._close_store(dir_fd)
            self._record_permission_failure("could not enumerate the store", exc)
            return
        try:
            for index, name in enumerate(names):
                if index >= MAX_TIGHTEN_ENTRIES:
                    self._record_once(
                        CODE_STORE_SCAN_CAPPED,
                        f"stopped tightening the store after {MAX_TIGHTEN_ENTRIES} entries; "
                        f"{len(names) - MAX_TIGHTEN_ENTRIES} were left as they were",
                    )
                    break
                self._tighten_entry(dir_fd, name)
        finally:
            self._close_store(dir_fd)

    # -- the no-follow primitives ------------------------------------------

    def _open_store(self) -> Optional[int]:
        """A directory fd for the store, opened ``O_NOFOLLOW``. ``None`` on failure.

        Every tightening operation is performed **relative to this fd**, so the
        directory cannot be swapped for a symlink between the check and the
        chmod. Never raises.
        """
        try:
            dir_fd = os.open(self._data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            # O_NOFOLLOW on the ROOT, which is what review found missing: the
            # per-entry guard was doing careful work while already standing
            # inside the attacker's directory.
            #
            # The errno is NOT what the obvious reading predicts, and this was
            # measured rather than assumed. ``O_NOFOLLOW | O_DIRECTORY`` on a
            # symlink-to-a-directory fails with **ENOTDIR** on Linux, not
            # ELOOP: O_NOFOLLOW means the symlink itself is the object, and a
            # symlink is not a directory. An ELOOP-only check therefore fell
            # through to a generic permission failure — the right refusal with
            # the wrong name on it, which is the fault an operator then goes
            # looking for in the wrong place. ENOTDIR is ambiguous on its own
            # (a regular file at the store path gives it too), so it is
            # confirmed with an ``lstat`` before being called a symlink.
            if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR) and self._is_link():
                self._note_root_symlink()
            elif exc.errno != errno.ENOENT:
                self._record_permission_failure("could not open the store directory", exc)
            return None
        self._root_is_symlink = False
        return dir_fd

    @staticmethod
    def _close_store(dir_fd: int) -> None:
        try:
            os.close(dir_fd)
        except OSError:
            # A descriptor that will not close is already gone; there is no
            # degradation left to record and nothing a host could do with one.
            return

    def _tighten_entry(self, dir_fd: int, name: str) -> None:
        r"""chmod one entry to 0600 **without ever following a symlink**.

        Measured before this existed: a planted ``store/evil.jsonl ->
        ../victim.txt`` at 0644 came back **0600** after one remember+recall.
        It only tightens and planting needs the same uid, so it is not a
        privilege escalation — but chmod-ing arbitrary files the user owns is a
        way to break a system (a file another service has to read), and
        "tighten my store" has to mean *my store*.

        ``os.open(..., O_NOFOLLOW, dir_fd=…)`` is what closes it properly: a
        symlink fails the open with ``ELOOP`` rather than being checked and
        then raced. ``os.chmod(follow_symlinks=False)`` is not usable as the
        primary defence — Linux does not support it, and
        ``os.chmod in os.supports_follow_symlinks`` is ``False`` there — so it
        is not relied on at all; the fd is the mechanism on every platform.

        Only a **regular file** is chmodded. A directory, a fifo, a socket or a
        device inside a memory store is not something this module created and
        not something it will modify.
        """
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                self._note_symlink()
            elif exc.errno == errno.ENOENT:
                # The scope file for a visibility never written. Expected.
                return
            elif exc.errno == errno.EISDIR:
                self._note_non_file()
            else:
                self._record_permission_failure("could not open a store entry", exc)
            return
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                self._note_non_file()
                return
            if stat.S_IMODE(info.st_mode) != PRIVATE_FILE_MODE:
                os.fchmod(fd, PRIVATE_FILE_MODE)
            self._permissions_ok = True
        except OSError as exc:
            self._record_permission_failure("could not make a store file private", exc)
        finally:
            # Through the shared helper, not an inline try/except: a ``return``
            # inside a ``finally`` swallows whatever was in flight, including a
            # KeyboardInterrupt.
            self._close_store(fd)

    # -- recording, deduplicated ------------------------------------------

    def _note_symlink(self) -> None:
        """Count a skipped symlink; record the first one only.

        The count is the useful number — one record per entry per operation
        would flood the bounded ledger and evict everything else — and the
        record carries **no path**, because a store path can embed a record id
        and an id is content.
        """
        self._symlinks_skipped += 1
        self._record_once(
            CODE_STORE_SYMLINK,
            "a symlink inside the memory store was skipped rather than followed; "
            "see store_symlinks_skipped for the running count",
        )

    def _is_link(self) -> bool:
        """Whether the store path is a symlink right now. Never raises."""
        try:
            return stat.S_ISLNK(self._data_dir.lstat().st_mode)
        except OSError:
            return False

    def _root_refusal(self) -> Optional[Degradation]:
        """A degradation if the store path is a symlink right now, else ``None``.

        Checked per operation rather than cached from construction, because a
        link can be planted after this object was built — and checked in the
        WORKER, so the check is inside the caller's deadline like everything
        else that touches the filesystem.
        """
        if not self._is_link():
            return None
        self._note_root_symlink()
        return _degradation(
            "store",
            CODE_STORE_ROOT_SYMLINK,
            "the store path is a symlink; refusing to use it",
        )

    def _note_root_symlink(self) -> None:
        """Refuse the store and say so. Idempotent within one object."""
        self._root_is_symlink = True
        self._record_once(
            CODE_STORE_ROOT_SYMLINK,
            "the store path is a symlink; refusing to read or write through it, "
            "because following one means operating in a directory somebody else chose",
        )

    def _note_non_file(self) -> None:
        """Count an entry that is not a regular file; record the first."""
        self._non_files_skipped += 1
        self._record_once(
            CODE_STORE_NOT_REGULAR,
            "an entry in the memory store is not a regular file and was skipped; "
            "see store_non_files_skipped for the running count",
        )

    def _record_once(self, code: str, reason: str) -> None:
        """Record *code* the first time it happens, then never again."""
        if code in self._recorded_once:
            return
        self._recorded_once.add(code)
        self._record_abandoned(_degradation("permissions", code, reason))

    def _record_permission_failure(self, what: str, exc: BaseException) -> None:
        """Record the first failure of a run; count the rest. Never raises.

        C3 asks for a recorded *transition*. One record per failed write would
        be a flood that evicts the bounded ledger during precisely the outage
        the ledger exists to describe, so the count is what carries the
        repetition and :attr:`store_permission_failures` exposes it.
        """
        self._permission_failures += 1
        if not self._permissions_ok:
            return
        self._permissions_ok = False
        self._record_abandoned(_degradation("permissions", CODE_PERMISSIONS, what, exc))

    # -- introspection ------------------------------------------------------

    @property
    def store_symlinks_skipped(self) -> int:
        """How many symlinks inside the store have been skipped, not followed.

        Non-zero means something put a symlink in the memory store. Nothing
        this module does creates one.
        """
        return self._symlinks_skipped

    @property
    def store_non_files_skipped(self) -> int:
        """Entries at a store path that were not regular files, and were skipped.

        A directory, fifo, socket or device planted at a scope-file name. Not
        something this module created, so not something it modifies — but
        silently returning made a tampered store look ordinary.
        """
        return self._non_files_skipped

    @property
    def store_root_is_symlink(self) -> bool:
        """Whether the store path is a symlink, which makes it unusable.

        Writes are refused rather than followed. Re-evaluated on every
        operation, not cached from construction: a link can be planted later.
        """
        return self._root_is_symlink

    @property
    def store_permission_failures(self) -> int:
        """How many times tightening the store's permissions has failed.

        Non-zero means the store may be readable by other accounts on this
        host. The first failure is on the abandoned ledger; this is what says
        it is still happening.
        """
        return self._permission_failures
