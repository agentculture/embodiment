"""Part of the tests in ``test_daemon_state.py``: ids and fallback."""

from __future__ import annotations

import os
import stat

import pytest

import embodiment.daemon.state as state_mod
from embodiment.daemon.state import (
    LEDGER_FILENAME,
    SESSION_ID_REJECTED_CODE,
    STATE_DIR_ENV_VAR,
    STATE_DIR_FALLBACK_CODE,
    STATE_DIR_TIGHTENED_CODE,
    DaemonState,
    _secure_fallback_dir,
    candidate_state_dirs,
    resolve_fallback_state_dir,
)
from tests import _daemon_state_support as _support

_clean_state_env = _support._clean_state_env
_isolated_tempdir = _support._isolated_tempdir


# ── DaemonState: bootstrap, fallback, status ────────────────────────────────


class TestDaemonState:
    def test_constructs_and_creates_its_directory(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        assert state.dir.is_dir()
        assert state.dir == (tmp_path / "state").resolve()

    def test_status_reports_dir_log_and_ledger(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        state.operational_log.write("started")
        status = state.status()
        assert status["state_dir"] == str(state.dir)
        assert status["operational_log"]["size_bytes"] > 0
        assert status["ledger"]["count"] == 0

    def test_falls_back_to_a_temp_dir_and_records_one_degradation(
        self, tmp_path, _isolated_tempdir
    ) -> None:
        blocked = tmp_path / "blocked"
        blocked.write_text("i am a file, not a directory")
        preferred = blocked / "sub" / "state"

        state = DaemonState(preferred)  # must not raise

        assert state.dir != preferred.resolve()
        assert state.dir.is_dir()
        status = state.ledger.status()
        assert status["count"] == 1
        assert status["last"]["code"] == STATE_DIR_FALLBACK_CODE

    def test_happy_path_records_no_bootstrap_degradation(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        assert state.ledger.status()["count"] == 0

    def test_default_state_dir_env_var_seam_is_honoured(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv(STATE_DIR_ENV_VAR, str(tmp_path / "via-env"))
        state = DaemonState()
        assert state.dir == (tmp_path / "via-env").resolve()

    def test_open_transcript_handles_an_empty_session_id(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        transcript = state.open_transcript("")
        transcript.write("user", "hi")  # must not raise
        assert transcript.path.exists()


# ── fix 1 (BLOCKER): path traversal in DaemonState.open_transcript ─────────


class TestOpenTranscriptRejectsUnsafeSessionIds:
    """``session_id`` will eventually arrive from network clients — untrusted.

    Every case here must land inside the sessions directory, never raise, and
    never write the rejected id's raw text to the ledger.
    """

    UNSAFE_IDS = [
        "../../x",
        "../../../etc/passwd",
        "/etc/passwd",
        "a\x00b",
        "x" * 10_000,
        "..",
        ".",
        "a\\b",  # the other OS's path separator — still outside the charset
        "",
    ]

    @pytest.mark.parametrize("bad_id", UNSAFE_IDS)
    def test_rejected_ids_stay_contained_within_the_sessions_dir(self, tmp_path, bad_id) -> None:
        state = DaemonState(tmp_path / "state")
        sessions_dir = (state.dir / "sessions").resolve()

        transcript = state.open_transcript(bad_id)

        assert transcript.path.resolve().is_relative_to(sessions_dir)

    @pytest.mark.parametrize("bad_id", UNSAFE_IDS)
    def test_rejected_ids_record_exactly_one_degradation(self, tmp_path, bad_id) -> None:
        state = DaemonState(tmp_path / "state")
        state.open_transcript(bad_id)
        codes = [r.code for r in state.ledger.read_all()]
        assert codes.count(SESSION_ID_REJECTED_CODE) == 1

    # "." is excluded: a single-character id is trivially a substring of
    # almost any text (e.g. a float timestamp), so it cannot demonstrate
    # anything about leakage either way.
    @pytest.mark.parametrize("bad_id", [i for i in UNSAFE_IDS if len(i) > 1])
    def test_the_rejected_ids_raw_text_never_reaches_the_ledger(self, tmp_path, bad_id) -> None:
        state = DaemonState(tmp_path / "state")
        state.open_transcript(bad_id)
        raw = state.ledger.path.read_text(encoding="utf-8", errors="surrogateescape")
        assert bad_id not in raw

    def test_a_valid_session_id_is_used_verbatim_and_never_rejected(self, tmp_path) -> None:
        state = DaemonState(tmp_path / "state")
        transcript = state.open_transcript("session-abc123_ok.v2")
        assert transcript.path.name == "session-abc123_ok.v2.jsonl"
        assert state.ledger.status()["count"] == 0

    def test_writing_through_a_rejected_id_still_produces_a_working_transcript(
        self, tmp_path
    ) -> None:
        state = DaemonState(tmp_path / "state")
        transcript = state.open_transcript("../../escape")
        transcript.write("user", "hello despite the bad id")  # must not raise
        assert "hello despite the bad id" in transcript.path.read_text(encoding="utf-8")


# ── fix 2 (MAJOR): transcripts and everything else are private on disk ─────


class TestFilesAndDirectoriesArePrivateRegardlessOfUmask:
    def test_everything_is_private_under_a_permissive_umask(self, tmp_path) -> None:
        old_umask = os.umask(0o022)
        try:
            state = DaemonState(tmp_path / "state")
            state.operational_log.write("started")
            state.ledger.append("some-code", "some detail")
            transcript = state.open_transcript("sess-1")
            transcript.write("user", "hi")

            def group_or_other_bits(path) -> int:
                return stat.S_IMODE(path.stat().st_mode) & 0o077

            assert group_or_other_bits(state.dir) == 0
            assert group_or_other_bits(state.dir / "sessions") == 0
            assert group_or_other_bits(state.operational_log.path) == 0
            assert group_or_other_bits(state.ledger.path) == 0
            assert group_or_other_bits(transcript.path) == 0
        finally:
            os.umask(old_umask)

    def test_the_atomic_rewrite_temp_file_is_private_before_it_is_renamed(
        self, tmp_path, monkeypatch
    ) -> None:
        """Spies on ``os.replace`` to catch the temp file's mode the instant
        before it becomes the final path — the file named explicitly in the
        review's fix request.

        Updated for the append-below-the-bound fix (this round): a single
        small write no longer takes the rewrite path at all (that is the
        fix), so ``os.replace`` is exercised directly through
        ``_bounded_rewrite_append`` — the only remaining caller of
        ``os.replace`` in this module — rather than through ``OperationalLog``.
        """
        old_umask = os.umask(0o022)
        seen_modes: list[int] = []
        real_replace = os.replace

        def spy_replace(src, dst):
            seen_modes.append(stat.S_IMODE(os.stat(src).st_mode))
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", spy_replace)
        try:
            state_mod._bounded_rewrite_append(
                tmp_path / "op.log", "hello", max_bytes=10_000, low_water_bytes=7_500
            )
        finally:
            os.umask(old_umask)

        assert seen_modes == [0o600]

    def test_a_pre_existing_over_open_state_dir_is_tightened_and_recorded(self, tmp_path) -> None:
        loose = tmp_path / "state"
        loose.mkdir(mode=0o777)
        os.chmod(loose, 0o777)  # mkdir's mode= is itself umask-masked; force it

        state = DaemonState(loose)

        assert stat.S_IMODE(state.dir.stat().st_mode) == 0o700
        codes = [r.code for r in state.ledger.read_all()]
        assert STATE_DIR_TIGHTENED_CODE in codes


# ── fix 3: the fallback directory is deterministic, findable, and guarded ──


class TestFallbackStateDirIsDeterministicAndGuarded:
    def test_two_constructions_with_the_same_blocked_dir_share_one_fallback(
        self, tmp_path, _isolated_tempdir
    ) -> None:
        blocked = tmp_path / "blocked"
        blocked.write_text("i am a file")
        preferred = blocked / "sub" / "state"

        first = DaemonState(preferred)
        second = DaemonState(preferred)

        assert first.dir == second.dir == resolve_fallback_state_dir()

    def test_candidate_state_dirs_lists_preferred_then_fallback(
        self, tmp_path, monkeypatch, _isolated_tempdir
    ) -> None:
        monkeypatch.setenv(STATE_DIR_ENV_VAR, str(tmp_path / "preferred"))
        candidates = candidate_state_dirs()
        assert candidates == [(tmp_path / "preferred").resolve(), resolve_fallback_state_dir()]

    def test_a_status_reader_finds_a_fallen_back_daemon_via_candidate_state_dirs(
        self, tmp_path, monkeypatch, _isolated_tempdir
    ) -> None:
        blocked = tmp_path / "blocked"
        blocked.write_text("i am a file")
        preferred = blocked / "sub" / "state"
        monkeypatch.setenv(STATE_DIR_ENV_VAR, str(preferred))

        state = DaemonState()

        found = [d for d in candidate_state_dirs() if (d / LEDGER_FILENAME).exists()]
        assert found == [state.dir]

    def test_a_symlinked_fallback_is_refused_and_a_random_one_used_instead(
        self, tmp_path, _isolated_tempdir
    ) -> None:
        deterministic = resolve_fallback_state_dir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        deterministic.symlink_to(elsewhere)

        blocked = tmp_path / "blocked"
        blocked.write_text("i am a file")
        preferred = blocked / "sub" / "state"

        state = DaemonState(preferred)  # must not raise

        assert state.dir != deterministic
        assert not state.dir.is_symlink()
        codes = [r.code for r in state.ledger.read_all()]
        assert STATE_DIR_FALLBACK_CODE in codes

    def test_secure_fallback_dir_refuses_a_symlink(self, tmp_path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        link = tmp_path / "fallback-link"
        link.symlink_to(elsewhere)

        usable, detail = _secure_fallback_dir(link)

        assert usable is False
        assert "symlink" in detail

    def test_secure_fallback_dir_refuses_a_directory_owned_by_someone_else(
        self, tmp_path, monkeypatch
    ) -> None:
        """Exercises the ownership-mismatch branch directly (white-box): this
        sandbox has no privilege to actually chown a directory to a different
        real uid, so ``os.getuid`` is monkeypatched for the DURATION OF THIS
        CHECK ONLY (unlike ``resolve_fallback_state_dir``, which is not
        called here, so the patch cannot also change the candidate path's
        name — see the report for what this does and does not prove)."""
        candidate = tmp_path / "owned-by-someone-else"
        candidate.mkdir()
        real_uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: real_uid + 1)

        usable, detail = _secure_fallback_dir(candidate)

        assert usable is False
        assert "owned by uid" in detail
