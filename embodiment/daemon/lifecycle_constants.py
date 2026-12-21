"""embodiment.daemon.lifecycle_constants — the constants of the daemon lifecycle.

Moved out of ``lifecycle`` unchanged; ``lifecycle`` re-exports every name.
"""

from __future__ import annotations

import re

#: The daemon's exclusive claim, in the state directory t4 resolves.
PIDFILE_NAME = "daemon.pid"


#: Where the child's stdout and stderr land. Not the operational log: this is
#: the raw fd a crashing interpreter writes its traceback to.
DAEMON_STDERR_NAME = "daemon.err"


#: The daemon application, built by task ``t15``. A target that cannot be
#: imported makes ``start`` fail cleanly, naming it.
DEFAULT_TARGET = "embodiment.daemon.app:main"


#: Bumped when the pidfile record's shape changes; an unknown schema is read
#: as unusable rather than guessed at.
PIDFILE_SCHEMA = 1


#: How long the daemon's own graceful shutdown gets before the watchdog writes
#: what is unfinished and hard-exits. **Decision 19 (d9), derived from what a
#: stop actually has to do rather than from what was left over.** At 2.0 s the
#: app's share was 1.6 s and the end-of-session summary — a model call — was
#: scheduled inside ~0.24 s of it; a live stop at 17:16:55 on 2026-09-22
#: recorded ``session-summary-timeout 1.32 s; abandoned`` and
#: ``app-shutdown-incomplete: session``, so the memory record of the
#: conversation was rarely written on a default stop. The arithmetic that
#: keeps ``t21``'s "stop takes effect in < 5 s" true is below and pinned by
#: ``test_the_stop_clocks_nest``: 4.0 < 4.5, and 4.5 + 0.4 = 4.9 < 5.0.
DEFAULT_SHUTDOWN_DEADLINE = 4.0


#: How the watchdog's bound reaches the daemon APPLICATION. The target factory
#: (``embodiment.daemon.app:main``) takes no arguments and runs in the child,
#: so :func:`_child_main` exports ``--shutdown-deadline`` here before it
#: builds the target, and the app derives its own close budget strictly
#: below it. Two clocks bounding one shutdown — the watchdog at 2 s, the app
#: scheduling its summary and its memory close past 4 s — was how a stop
#: ended in ``lifecycle-hard-exit`` with the summary never written (CLAUDE.md
#: lesson 1: a clock sized against the wrong quantity becomes the measurement).
ENV_SHUTDOWN_DEADLINE = "EMBODIMENT_SHUTDOWN_DEADLINE"


#: How long :func:`stop` waits for ``SIGTERM`` to take effect before
#: escalating. Strictly greater than the deadline above, so a daemon that
#: honours its own bound is never killed for being slow (d9: 4.5 against a
#: 4.0 s watchdog).
DEFAULT_STOP_TIMEOUT = 4.5


#: How long :func:`stop` waits after ``SIGKILL`` before reporting the stop
#: unconfirmed. ``DEFAULT_STOP_TIMEOUT + DEFAULT_KILL_GRACE`` is the whole
#: bound, and it stays under the plan's 5 s: raising the watchdog to 4.0 s
#: (d9) spent the slack this grace used to hold, and a process that has
#: ignored SIGKILL for 0.4 s is not going to answer at 1.0 s either — the
#: outcome is the same "unconfirmed" report, 0.6 s sooner.
DEFAULT_KILL_GRACE = 0.4


#: How long :func:`start` waits for the child to take its record to
#: ``running``. A counter that increments, not ``armed == True``: start does
#: not claim success until the daemon says it is running.
DEFAULT_START_CONFIRM_TIMEOUT = 3.0


#: ``daemon.err`` is the child's raw fd, so it cannot be bounded *within* a
#: run. It is bounded *across* runs: a file larger than this is truncated at
#: the next ``start``, with one degradation naming the discarded byte count.
DEFAULT_STDERR_LOG_MAX_BYTES = 1_000_000


STATE_RUNNING = "running"


STATE_STOPPED = "stopped"


STATE_DEAD_UNCLEAN = "dead (unclean)"


STATE_UNAVAILABLE = "state unavailable"


STALE_PIDFILE_RECLAIMED_CODE = "lifecycle-stale-pidfile-reclaimed"


STOP_ESCALATED_CODE = "lifecycle-stop-escalated"


STOP_UNCONFIRMED_CODE = "lifecycle-stop-unconfirmed"


STOP_TARGET_CHANGED_CODE = "lifecycle-stop-target-changed"


IDENTITY_UNVERIFIABLE_CODE = "lifecycle-identity-unverifiable"


SIGNAL_FAILED_CODE = "lifecycle-signal-failed"


REFUSED_PID_CODE = "lifecycle-refused-pid"


HARD_EXIT_CODE = "lifecycle-hard-exit"


THREADS_LINGERING_CODE = "lifecycle-threads-lingering"


TARGET_UNAVAILABLE_CODE = "lifecycle-target-unavailable"


TARGET_INVALID_CODE = "lifecycle-target-invalid"


TARGET_FAILED_CODE = "lifecycle-target-failed"


SHUTDOWN_FAILED_CODE = "lifecycle-shutdown-failed"


CHILD_EXITED_EARLY_CODE = "lifecycle-child-exited-early"


START_UNCONFIRMED_CODE = "lifecycle-start-unconfirmed"


START_BUSY_CODE = "lifecycle-start-busy"


NO_STATE_DIR_CODE = "lifecycle-no-state-dir"


STDERR_LOG_TRUNCATED_CODE = "lifecycle-stderr-log-truncated"


#: Exit codes the daemon *process* uses. Distinct from the CLI's 0/1/2 policy:
#: these are what ``stop`` and ``status`` report back about the child.
DAEMON_EXIT_HARD = 3


DAEMON_EXIT_TARGET_UNAVAILABLE = 2


DAEMON_EXIT_TARGET_FAILED = 4


_PRIVATE_FILE_MODE = 0o600


_POLL_INTERVAL = 0.02


_ACQUIRE_ATTEMPTS = 6


_ACQUIRE_RETRY_INTERVAL = 0.05


#: The one prefix that marks a candidate state directory as unusable rather
#: than merely absent. ``_scan`` keys its error on it, so the wording is
#: load-bearing and lives in one place.
_UNUSABLE_PREFIX = "unusable state directory"


#: Where ``starttime`` (``/proc/<pid>/stat`` field 22) sits once the line has
#: been split after its last ``)``: the remaining fields begin at field 3, so
#: 22 - 3 = 19. See :func:`_parse_start_time` for why the split is not a plain
#: ``.split()``.
_STARTTIME_INDEX_AFTER_COMM = 19


#: A pidfile bigger than this was not written by us; refuse to parse it.
_MAX_PIDFILE_BYTES = 64_000


#: ``package.module:attribute``. No dots in the attribute, no separators, no
#: leading dash (which would otherwise reach the child interpreter as a flag),
#: nothing outside the identifier charset — so a target string can never carry
#: a path traversal, a shell metacharacter, a NUL or a bidi run.
#: ``re.ASCII`` carries the "nothing outside the identifier charset" promise
#: above: unflagged, ``\w`` matches every Unicode letter and digit, which is
#: exactly the widening this pattern exists to refuse.
_TARGET_RE = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*$", re.ASCII)


_MAX_TARGET_LEN = 200


#: Everything recorded goes through this, once (one sanitiser, one code path).
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]")


_MAX_TOKEN_LEN = 60


#: How many trailing ledger entries ``status`` carries. Enough to see what led
#: to an unclean death without turning a status call into a log dump.
_LEDGER_TAIL = 5
