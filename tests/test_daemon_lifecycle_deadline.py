"""Part of the tests in ``test_daemon_lifecycle.py``: deadline and validators."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

import embodiment.daemon.lifecycle as lifecycle_mod
from embodiment.daemon.lifecycle import DEFAULT_TARGET, PIDFILE_NAME
from embodiment.daemon.state import DaemonState
from tests import _daemon_lifecycle_support as _support
from tests._daemon_lifecycle_support import _NullRunnable

_isolated_state = _support._isolated_state
_never_spawn_the_real_daemon = _support._never_spawn_the_real_daemon
state_dir = _support.state_dir


class TestChildExportsTheShutdownDeadline:
    """Review finding 1: the runner's watchdog bound is the ONE clock the app sees.

    ``_child_main`` is where ``--shutdown-deadline`` becomes a number; the
    target factory runs in the same process, so the environment is the seam
    it reads (``embodiment.daemon.app.main`` takes no arguments).
    """

    def test_the_child_exports_its_deadline_before_building_the_target(
        self, state_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, object] = {}

        class Target:
            def run(self, stop_event: threading.Event) -> int:
                return 0

        def factory() -> Target:
            seen["env"] = os.environ.get(lifecycle_mod.ENV_SHUTDOWN_DEADLINE)
            return Target()

        def fake_run_daemon(runnable: object, **kwargs: object) -> int:
            seen["runner_deadline"] = kwargs.get("shutdown_deadline")
            return 0

        monkeypatch.delenv(lifecycle_mod.ENV_SHUTDOWN_DEADLINE, raising=False)
        monkeypatch.setattr(lifecycle_mod, "resolve_target", lambda target: (factory, None))
        monkeypatch.setattr(lifecycle_mod, "run_daemon", fake_run_daemon)

        code = lifecycle_mod._child_main(
            ["--state-dir", str(state_dir), "--shutdown-deadline", "0.7"]
        )

        assert code == 0
        assert seen["env"] is not None
        assert float(str(seen["env"])) == 0.7
        assert seen["runner_deadline"] == 0.7


class TestTheAsciiValidatorsStayAscii:
    """The `\\w`/`\\d` rewrite (SonarCloud S6353) must not widen what is accepted.

    `\\w` unflagged matches every Unicode letter and digit, so an import
    target, a temp-file name and a volume line would all start accepting
    scripts the validators exist to refuse. `re.ASCII` is what keeps the
    rewrite equivalent — these tests are the proof, not the comment.
    """

    @pytest.mark.parametrize(
        "target",
        [
            "embodiment.daemon.app:main",
            "a_1.b2:c",
        ],
    )
    def test_an_ascii_target_is_still_accepted(self, target: str) -> None:
        assert lifecycle_mod._TARGET_RE.match(target)

    @pytest.mark.parametrize(
        "target",
        [
            "embodiment.דאמון:main",  # Hebrew module name
            "app:mаin",  # Cyrillic a in the attribute
            "app:main٠",  # Arabic-Indic digit
            "-app:main",
            "app:ma.in",
        ],
    )
    def test_a_non_ascii_or_malformed_target_is_still_refused(self, target: str) -> None:
        assert lifecycle_mod._TARGET_RE.match(target) is None

    def test_the_volume_line_only_reads_ascii_digits(self) -> None:
        from embodiment.audio import host as host_module

        assert host_module._WPCTL_VOLUME_RE.search("Volume: 0.41")
        assert host_module._WPCTL_VOLUME_RE.search("Volume: ٠.١١") is None

    def test_the_temp_file_pattern_only_matches_ascii_tokens(self) -> None:
        from embodiment.daemon import state as state_module

        assert state_module._TMP_FILE_RE.match(".daemon.pid.ab12CD.tmp")
        assert state_module._TMP_FILE_RE.match(".daemon.pid.אב.tmp") is None


class TestTheStopReasonIsKept:
    """S1172: `request_stop`'s reason stopped being discarded.

    Three stops look identical in a pidfile that records only an exit code:
    a signal, the target returning on its own, and the control API. Keeping
    the reason is what lets `status` tell them apart after the fact — and it
    goes through the module's one sanitiser, so a caller cannot write a path,
    a newline or a bidi run into the record.
    """

    def test_the_reason_reaches_the_exit_record_and_the_status(self, tmp_path: Path) -> None:
        state = DaemonState(tmp_path / "state")
        pidfile = lifecycle_mod.PidFile(state.dir / PIDFILE_NAME)
        assert pidfile.acquire()
        exits: list[int] = []
        runner = lifecycle_mod.DaemonRunner(
            runnable=_NullRunnable(),
            state=state,
            pidfile=pidfile,
            target=DEFAULT_TARGET,
            exit_process=exits.append,
        )
        runner.request_stop("control-api")
        runner._finalise(0, hard=False)

        record, _ = pidfile.read()
        assert record is not None
        assert record["stop_reason"] == "control-api"
        assert lifecycle_mod.status(state_dir=state.dir).to_dict()["stop_reason"] == "control-api"

    def test_a_hostile_reason_is_sanitised_before_it_is_recorded(self, tmp_path: Path) -> None:
        state = DaemonState(tmp_path / "state2")
        pidfile = lifecycle_mod.PidFile(state.dir / PIDFILE_NAME)
        assert pidfile.acquire()
        runner = lifecycle_mod.DaemonRunner(
            runnable=_NullRunnable(),
            state=state,
            pidfile=pidfile,
            target=DEFAULT_TARGET,
            exit_process=lambda code: None,
        )
        # Built with chr(), never written literally: a bidi character in a
        # source file is its own finding (S6389), and the point here is what
        # the sanitiser does with it, not what the file looks like.
        runner.request_stop("/etc/passwd\n" + chr(0x202E) + "evil")
        runner._finalise(0, hard=False)

        record, _ = pidfile.read()
        assert record is not None
        written = record["stop_reason"]
        assert "/" not in written
        assert "\n" not in written
        assert chr(0x202E) not in written

    def test_a_daemon_that_never_stopped_records_no_reason(self, tmp_path: Path) -> None:
        state = DaemonState(tmp_path / "state3")
        pidfile = lifecycle_mod.PidFile(state.dir / PIDFILE_NAME)
        assert pidfile.acquire()
        runner = lifecycle_mod.DaemonRunner(
            runnable=_NullRunnable(),
            state=state,
            pidfile=pidfile,
            target=DEFAULT_TARGET,
            exit_process=lambda code: None,
        )
        runner._finalise(0, hard=False)

        record, _ = pidfile.read()
        assert record is not None
        assert record["stop_reason"] is None
