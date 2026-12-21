"""Status and close of :class:`embodiment.memory.RoomMemory`."""

from __future__ import annotations

from concurrent.futures import Future, wait
from typing import Any, Optional

from embodiment.memory_codes import (
    CODE_ABANDONED_RECALL,
    CODE_CLOSED,
    CODE_REMEMBER_UNCONFIRMED_AT_CLOSE,
)
from embodiment.memory_common import (
    _MAX_REASON_LEN,
    DEFAULT_CLOSE_DEADLINE,
    SIMILARITY_THRESHOLD_CALIBRATED,
)
from embodiment.memory_helpers import _degradation, _settled
from embodiment.memory_results import CloseReport
from embodiment.safe_reason import safe_label


class _RoomLifecycle:
    """A mixin of :class:`embodiment.memory.RoomMemory` (methods unchanged)."""

    @property
    def last_relevance(self) -> Optional[float]:
        """The best similarity the last completed SEMANTIC recall scored."""
        return self._last_relevance

    def status(self) -> dict[str, Any]:
        """The recall surface a host reports: embedder role, mode in effect, counters.

        ``last_recall_mode`` is what the last completed recall actually ran
        under (C3) — never the configured mode. Every counter only increments.
        """
        state = self._embedder_state()
        cache = self._vector_cache
        with self._lock:
            return {
                "last_recall_mode": self._last_mode,
                "embedder": {
                    "role": self._embedder_role(),
                    "configured": self._semantic_ready,
                    "online": state.get("online"),
                    "reason": str(state.get("reason") or "")[:_MAX_REASON_LEN],
                },
                "similarity_threshold": self._threshold,
                "threshold_calibrated": SIMILARITY_THRESHOLD_CALIBRATED,
                "last_relevance": self._last_relevance,
                "semantic": dict(self._semantic),
                "backfill": dict(self._backfill, running=self._backfill_running),
                "vector_cache": {
                    "configured": cache is not None,
                    "model": getattr(cache, "model", None),
                    "dropped": self._vectors_dropped,
                    "degradations": len(getattr(cache, "degradations", ()) or ()),
                },
            }

    # -- the abandoned worker ----------------------------------------------

    def _abandon(self, future: "Future[Any]", deadline: float) -> None:
        """Reap a worker that outlived its deadline, whenever it finishes.

        Two things have to be true and neither is automatic. The future's
        exception must be *retrieved*, or the interpreter reports it as
        unraisable from a thread the host never started; and the failure must be
        *recorded*, or a late error is a silent degradation. So it is collected
        onto the bounded ledger and never raised — the turn that asked for this
        recall is long over, and failing a later, unrelated turn with it would
        be the worse of the two lies.
        """

        def reap(done: "Future[Any]") -> None:
            try:
                error = done.exception()
            except Exception as exc:  # noqa: BLE001  # a cancelled future has no exception
                error = exc
            if error is None:
                return
            with self._lock:
                self._record_abandoned(
                    _degradation(
                        "recall",
                        CODE_ABANDONED_RECALL,
                        f"a recall abandoned after {deadline}s failed later",
                        error,
                    )
                )

        future.add_done_callback(reap)

    # -- teardown -----------------------------------------------------------

    def close(self, deadline: float = DEFAULT_CLOSE_DEADLINE) -> CloseReport:
        """Stop accepting work, wait at most *deadline* for writes, and report.

        Idempotent, callable with no arguments, and never raises.

        New work is refused **immediately**; then in-flight *writes* get up to
        *deadline* to confirm. In-flight *reads* are abandoned without waiting —
        a dropped read costs nothing, and spending a shutdown budget on one
        would be spending it on the wrong thing.

        The return value is the point. An earlier version returned ``None``
        instantly with work still pending and no account of it, which left a
        host with a promise it could not keep: *either it is eventually written,
        or a degradation says it was not*. On a bounded shutdown neither was
        true. Now every write still in flight at the deadline is named in
        :attr:`CloseReport.unconfirmed` **and** carries a
        :data:`CODE_REMEMBER_UNCONFIRMED_AT_CLOSE` degradation, on the report
        and on :attr:`abandoned`, so a host reading either surface sees it.

        The process-exit hazard, and how to escape it
        ----------------------------------------------
        ``ThreadPoolExecutor``'s worker threads are **non-daemon**, and CPython
        joins them at interpreter exit. Two consequences, both measured in a
        child process by ``tests/test_memory.py``:

        * A write left ``unconfirmed`` here still **lands** on a normal exit.
          That is why this module does not make the workers daemon threads. It
          cannot have both: daemon threads would not be joined, but
          ``concurrent.futures`` also registers its own ``_python_exit`` hook
          that joins every worker regardless, and unregistering it is a
          process-global act that would reach into a host's other pools. Given
          the choice, **a slow exit beats a lost heard line**.
        * So the *process* can be held for as long as a store call takes — up to
          eidetic's 10 s embedder timeout — no matter how small *deadline* is.
          A host that needs a bounded ``stop`` must therefore **hard-exit**
          (``os._exit``) once this returns, after recording
          :attr:`CloseReport.unconfirmed` in its own crash ledger. That is a
          real loss of those records, and it is a decision only the host can
          make; what this method guarantees is that the host makes it knowing
          exactly which ids are at stake.

        An injected executor belongs to the host and is left running; only one
        this object created is shut down, with ``wait=False`` so teardown cannot
        reintroduce the very stall the deadlines exist to bound.
        """
        with self._lock:
            self._closed = True
            writes = dict(self._writes)
            reads = list(self._reads)
        # The backfill exits at its next check; never waited for here.
        self._backfill_stop.set()
        self._backfill_wake.set()

        landed, unconfirmed, failed = self._settle_writes(writes, deadline)

        degradations = tuple(
            _degradation(
                "close",
                CODE_REMEMBER_UNCONFIRMED_AT_CLOSE,
                f"record {safe_label(identifier)} was still being written when close ran out of "
                f"{deadline}s; it MAY OR MAY NOT land — it lands on a normal process "
                "exit and is lost on a hard exit. Record this id before hard-exiting.",
            )
            for identifier in sorted(unconfirmed)
        )
        if degradations:
            with self._lock:
                for degradation in degradations:
                    self._record_abandoned(degradation)

        if self._owns_executor:
            self._shutdown_own_executor()

        return CloseReport(
            landed=tuple(sorted(landed)),
            unconfirmed=tuple(sorted(unconfirmed)),
            failed=tuple(sorted(failed)),
            reads_abandoned=sum(1 for future in reads if not future.done()),
            abandoned_dropped=self._abandoned_dropped,
            degradations=degradations,
        )

    def _settle_writes(
        self, writes: dict["Future[Any]", str], deadline: float
    ) -> tuple[list[str], list[str], list[str]]:
        """Wait at most *deadline* for *writes*; sort them into landed / unconfirmed / failed."""
        landed: list[str] = []
        unconfirmed: list[str] = []
        failed: list[str] = []
        if not writes:
            return landed, unconfirmed, failed
        try:
            wait(list(writes), timeout=max(0.0, float(deadline)))
        except Exception as exc:  # noqa: BLE001  # a failed wait is still a close
            with self._lock:
                self._record_abandoned(
                    _degradation("close", CODE_CLOSED, "waiting on in-flight writes failed", exc)
                )
        for future, identifier in writes.items():
            bucket = _settled(future)
            if bucket is None:
                unconfirmed.append(identifier)
            elif bucket:
                landed.append(identifier)
            else:
                failed.append(identifier)
        return landed, unconfirmed, failed

    def _shutdown_own_executor(self) -> None:
        """Shut down the executor this object created; a failure is recorded, never raised."""
        try:
            self._executor.shutdown(wait=False)
        except Exception as exc:  # noqa: BLE001  # teardown failure is not the host's problem
            with self._lock:
                self._record_abandoned(
                    _degradation("close", CODE_CLOSED, "executor shutdown failed", exc)
                )
