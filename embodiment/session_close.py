"""The session's end: ``close``, the summariser run and the summary write.

A mixin of :class:`embodiment.session.Session`; methods moved unchanged. The module
docstring sections below moved here with the code they describe.

``close()`` never raises, and never gets stuck without a report
------------------------------------------------------------------
Round 2 found two related defects: a raising ``memory.remember`` propagated
out of :meth:`Session.close`, and — because ``_closed`` was set ``True``
before the work ran and ``_close_report`` was only assigned at the very end —
a SECOND call after that first failure hit an assertion instead of returning
gracefully. Both are fixed the same way: the body of ``close()`` that can
fail runs inside a ``try`` whose ``except`` always produces a minimal, valid
report, so ``_close_report`` is unconditionally assigned before ``close()``
returns on every path, and a stored report is what a repeat call returns —
never re-derived, never re-attempted, and never assumed present without being
checked first.

Threading
---------
A :class:`Session` is **not** thread-safe. It is intended to be driven from
exactly one thread — the daemon's own turn loop, per the brief — and adds no
locking, because locking a single-writer object nobody asked for would only
hide a real bug (a second caller) behind an illusion of safety.

The one exception, noted where it happens: :meth:`Session.close` runs the
injected ``summarise`` callable on a **daemon** ``threading.Thread``, not a
``ThreadPoolExecutor``. Round 2 measured why the distinction matters in a
child process (``tests/test_session.py``'s
``test_hung_summariser_does_not_block_process_exit``): a
``ThreadPoolExecutor``'s worker threads are plain, non-daemon threads, and
``concurrent.futures`` registers an ``atexit`` hook that joins EVERY worker
thread it has ever created — regardless of ``shutdown(wait=False)`` — so a
summariser abandoned past its deadline left the whole process unable to exit
on its own; the probe script hit a 6s external timeout waiting for a process
whose own ``main()`` had already returned and printed its last line. A daemon
thread carries no such promise: the interpreter does not wait for it. The
worker thread never touches ``self`` — only the calling thread reads the
shared result box, once, after the wait — so no lock is needed even though a
timed-out worker keeps running in the background.
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from embodiment.memory import PRIVATE
from embodiment.session_constants import (
    CODE_CLOSE_ERROR,
    CODE_REMEMBER_DEFERRED,
    CODE_SUMMARY_BLANK,
    CODE_SUMMARY_ERROR,
    CODE_SUMMARY_INVALID_DEADLINE,
    CODE_SUMMARY_MEMORY_ERROR,
    CODE_SUMMARY_NOT_PROVIDED,
    CODE_SUMMARY_TIMEOUT,
    CODE_SUMMARY_WRITE_REFUSED,
    DEFAULT_ADDED_BY,
    DEFAULT_SUMMARY_DEADLINE,
    STARTED_BY_FIELD,
    SUMMARY_RECORD_TYPE,
    _safe_memory_code,
    _sanitize_deadline,
)
from embodiment.session_shapes import SessionCloseReport, Summariser, _SummaryResultBox
from embodiment.turn import is_speakable


class _SessionClose:
    """The close methods of :class:`~embodiment.session.Session`."""

    def close(
        self,
        summarise: Optional[Summariser] = None,
        *,
        deadline: float = DEFAULT_SUMMARY_DEADLINE,
    ) -> SessionCloseReport:
        """End the session. Idempotent, never raises, does not close ``memory``.

        With no *summarise* (or one that raises, returns blank, or overruns
        *deadline*), writes NOTHING and reports why. Otherwise writes exactly
        ONE attributed :data:`SUMMARY_RECORD_TYPE` record through
        ``memory.remember`` and reports whether it landed, was deferred, or
        was refused — including when ``memory.remember`` itself raised.

        A second call returns the SAME report object without doing any work
        again — a different *summarise* passed to a later call is ignored,
        by design: this method commits to its first answer. This holds even
        if the FIRST call's own bookkeeping somehow failed: ``_closed`` and
        ``_close_report`` are set together, inside one ``try``/``except``, so
        there is no window where the session is marked closed with no report
        to show for it.
        """
        if self._closed:
            if self._close_report is not None:
                return self._close_report
            # Structurally unreachable given the assignment below always
            # running before `_closed` is read again — checked rather than
            # trusted, per this module's own discipline elsewhere.
            return self._build_report()

        self._closed = True
        try:
            self._run_close(summarise, deadline)
        except Exception as exc:  # noqa: BLE001  # close() must never raise, per its own contract
            self._record_degradation(
                CODE_CLOSE_ERROR,
                f"close() raised {type(exc).__name__}; a minimal report was recorded instead",
            )
        report = self._build_report()
        self._close_report = report
        return report

    def _run_close(self, summarise: Optional[Summariser], deadline: float) -> None:
        """The work :meth:`close` does. Sets ``self._close_*`` fields it owns.

        Split out from :meth:`close` so the try/except there covers
        everything below, including a defect in this method itself.
        """
        self._close_landed = False
        self._close_deferred = False
        self._close_skip_reason: Optional[str] = None
        self._close_turns_summarised = 0

        if summarise is None:
            self._close_skip_reason = CODE_SUMMARY_NOT_PROVIDED
            return

        # A reply the daemon started paraphrases untrusted text: never summarised into
        # memory (D5 t17 review, N11).
        window_snapshot = [m for m in self.messages() if STARTED_BY_FIELD not in m]
        self._close_turns_summarised = len(window_snapshot)
        summary_text, skip_reason = self._run_summariser(summarise, deadline, window_snapshot)
        self._close_skip_reason = skip_reason
        if summary_text is not None:
            landed, deferred, skip_reason = self._write_summary(
                summary_text, self._close_turns_summarised
            )
            self._close_landed = landed
            self._close_deferred = deferred
            self._close_skip_reason = skip_reason

    def _build_report(self) -> SessionCloseReport:
        """Assemble the report from whatever ``_run_close`` managed to set.

        Every field defaults safely (``getattr`` with a fallback) so a
        ``_run_close`` that failed before setting its own attributes still
        produces a valid, honest report rather than an ``AttributeError``.
        """
        return SessionCloseReport(
            turns_seen=self._turns_seen,
            records_written=self._records_written,
            summary_landed=getattr(self, "_close_landed", False),
            summary_deferred=getattr(self, "_close_deferred", False),
            summary_skipped=getattr(self, "_close_skip_reason", None) is not None,
            summary_skip_reason=getattr(self, "_close_skip_reason", None),
            turns_summarised=getattr(self, "_close_turns_summarised", 0),
            degradations=tuple(self._degradations),
            degradation_counts=dict(self._degradation_counts),
            degradations_dropped=self._degradations_dropped,
        )

    def _run_summariser(
        self, summarise: Summariser, deadline: float, messages: list[dict[str, Any]]
    ) -> tuple[Optional[str], Optional[str]]:
        """Run *summarise* on a daemon thread, bounded by *deadline*.

        ``(text_or_None, skip_reason_or_None)``. See the module docstring's
        "Threading" section for why this is a daemon ``threading.Thread``
        rather than a ``ThreadPoolExecutor``: the latter's non-daemon workers
        measurably block process exit even after ``shutdown(wait=False)``,
        which a background daemon session can never afford. A worker that
        outlives the deadline is abandoned: its eventual result, success or
        failure, is never acted on — matching the "write NOTHING rather than
        a bad summary" rule exactly, including the case where it would have
        succeeded moments late.
        """
        resolved_deadline, invalid = _sanitize_deadline(deadline)
        if invalid:
            self._record_degradation(
                CODE_SUMMARY_INVALID_DEADLINE,
                "close(deadline=...) was not a usable non-negative finite number; "
                f"substituted {resolved_deadline}s",
            )

        box = _SummaryResultBox()

        def worker() -> None:
            try:
                box.value = summarise(messages)
            except Exception as exc:  # noqa: BLE001  # the injected summariser is untrusted
                box.error = exc
            finally:
                box.done.set()

        try:
            thread = threading.Thread(target=worker, name="embodiment-session-close", daemon=True)
            thread.start()
        except Exception as exc:  # noqa: BLE001  # starting the worker must not crash close()
            self._record_degradation(
                CODE_SUMMARY_ERROR, f"could not start summariser thread: {type(exc).__name__}"
            )
            return None, CODE_SUMMARY_ERROR

        finished = box.done.wait(timeout=resolved_deadline)
        if not finished:
            self._record_degradation(
                CODE_SUMMARY_TIMEOUT,
                f"summarise did not return within {resolved_deadline}s; abandoned "
                "and not written",
            )
            return None, CODE_SUMMARY_TIMEOUT
        if box.error is not None:
            self._record_degradation(
                CODE_SUMMARY_ERROR, f"summarise raised {type(box.error).__name__}"
            )
            return None, CODE_SUMMARY_ERROR

        result = box.value
        if not isinstance(result, str) or not is_speakable(result):
            self._record_degradation(
                CODE_SUMMARY_BLANK,
                "summarise returned nothing with a letter or number; not written",
            )
            return None, CODE_SUMMARY_BLANK
        return result, None

    def _write_summary(
        self, summary_text: str, turns_summarised: int
    ) -> tuple[bool, bool, Optional[str]]:
        """``(landed, deferred, skip_reason)`` — the ONE end-of-session write."""
        try:
            result = self._memory.remember(
                summary_text,
                visibility=PRIVATE,
                record_type=SUMMARY_RECORD_TYPE,
                added_by=self._added_by if self._added_by is not None else DEFAULT_ADDED_BY,
                deadline=self._remember_deadline,
                metadata={"turns_seen": self._turns_seen, "turns_summarised": turns_summarised},
            )
        # memory is duck-typed and untrusted; see docstring
        except Exception as exc:  # noqa: BLE001
            self._record_degradation(
                CODE_SUMMARY_MEMORY_ERROR, f"memory.remember raised {type(exc).__name__}"
            )
            return False, False, CODE_SUMMARY_MEMORY_ERROR

        ok = bool(getattr(result, "ok", False))
        degradation = getattr(result, "degradation", None)
        code = getattr(degradation, "code", None)

        if ok:
            self._records_written += 1
            return True, False, None
        if code == CODE_REMEMBER_DEFERRED:
            return False, True, None

        self._record_degradation(
            CODE_SUMMARY_WRITE_REFUSED,
            f"the end-of-session summary was refused ({_safe_memory_code(code)})",
        )
        return False, False, CODE_SUMMARY_WRITE_REFUSED
