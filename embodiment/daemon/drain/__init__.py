"""The drain: the daemon's single writer for the ingest spool, plus newspaper retention.

The CLI verbs (:mod:`embodiment.cli._commands.memory`) only *enqueue*. This module
is the one consumer of ``<state dir>/ingest/inbox/``: :meth:`Drain.drain_once`
applies batches in enqueue order through :class:`~embodiment.memory.RoomMemory`
and moves each to ``done/`` (a receipt) or ``failed/`` (a safe reason) exactly
once. It is called from the daemon's heartbeat (``DaemonApp.pump``), so it is
bounded by a *budget* and never blocks past it.

Bounded by what it bounds (CLAUDE.md lesson 1)
----------------------------------------------
Two clocks, two quantities:

* the **pass budget** bounds how much of one heartbeat the drain may take.
  :func:`budget_for` derives it from ``poll_interval_s``: half the interval, so
  the rest of ``pump`` (out-features, the bus tick) keeps the other half and the
  heartbeat never slips a beat on the drain's account.
* the **record deadline** bounds one store job. It is
  ``min(memory.DEFAULT_WRITE_DEADLINE, remaining budget)``, so a hung store can
  never hold a pass past its budget: the job is deferred (RoomMemory reaps it in
  the background) and the pass stops.

One record per lock hold, and progress across passes
----------------------------------------------------
Every record is its own ``ingest_records([record])`` / forget call — one executor
job, one ``_STORE_LOCK`` hold — so a turn's recall waits behind at most one
record write, never a batch. A batch larger than one pass's budget is carried
over by an **in-memory cursor** keyed by batch id; without it a 400-item issue
would restart at record 0 every heartbeat and never finish. The cursor is
deliberately not persisted: a daemon killed mid-batch re-applies the whole batch
on restart, and that converges because every write is an upsert by id and every
forget of an archived record is reported as ``already_archived``.

Failures: permanent vs transient
--------------------------------
A record memory refuses as *invalid* (``invalid-record``) can never succeed; it
is recorded (``app-ingest-record-refused``), the rest of the batch is still
applied, and the batch ends in ``failed/`` naming the refused ids (ids only,
never text). Anything else — a deferred job, a saturated or closed layer, a
store error — is transient: the batch stays at the head of the inbox (order is
the contract: a forget must not overtake the ingest it follows), the stall is
recorded ONCE per stalled record (a ledger that fsyncs every append must not be
fed every heartbeat), and the head is retried after an exponential backoff.

Retention (operator decision q7)
--------------------------------
A newspaper issue's items are archived together 30 days after the issue date.
The drain is the single writer, so it sees every ``issue_date`` that enters the
store; it records each one in a small 0600 ledger beside the spool
(``newspaper-retention.json``: dates only, never text) BEFORE applying the batch,
so a crash can only leave an extra date, never a missing one. Retention is a pure
date check against that ledger — no store access while nothing has expired —
run at most every :data:`RETENTION_INTERVAL_S` (and on the first pass after a
start). An issue is archived when its age in UTC days reaches
:data:`RETENTION_DAYS`; the hourly cadence sits far inside the 29-to-31-day
window the spec allows. Expired issues are archived one ``forget_source`` at a
time inside the same budget; a date leaves the ledger only once its archive came
back clean.

Degrade, never raise. Every degradation goes through the injected *record*
callback (the daemon's ``_record``) under an ``app-ingest-*`` code; a callback
that raises is counted, never propagated.
"""

from __future__ import annotations

# isort: off
from embodiment.daemon.drain.types import APP_INGEST_BATCH_FAILED  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_COLLAPSED, APP_INGEST_LEDGER  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_RECORD_DEFERRED  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_RECORD_FAILED  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_RECORD_REFUSED  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_RETENTION_FAILED  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_RETENTION_UNDATED  # noqa: F401
from embodiment.daemon.drain.types import APP_INGEST_SPOOL, CODES, DrainReport  # noqa: F401
from embodiment.daemon.drain.types import HEARTBEAT_SHARE, MAX_RETRY_BACKOFF_S  # noqa: F401
from embodiment.daemon.drain.types import MIN_RECORD_BUDGET_S, RETENTION_DAYS  # noqa: F401
from embodiment.daemon.drain.types import RETENTION_INTERVAL_S, RETENTION_LEDGER_NAME  # noqa: F401
from embodiment.daemon.drain.types import RETENTION_RETRY_S, RETRY_BACKOFF_S  # noqa: F401
from embodiment.daemon.drain.types import RecordFn, _LEDGER_VERSION, _Pass  # noqa: F401
from embodiment.daemon.drain.types import _REASON_IDS, _SPOOL_BATCH_FAILED  # noqa: F401
from embodiment.daemon.drain.types import _first_code, _label, _parse_date  # noqa: F401
from embodiment.daemon.drain.types import budget_for  # noqa: F401
from embodiment.daemon.drain.service import Drain  # noqa: F401

# isort: on

# ── codes (the daemon's _record path) ────────────────────────────────────


# ── clocks ───────────────────────────────────────────────────────────────
