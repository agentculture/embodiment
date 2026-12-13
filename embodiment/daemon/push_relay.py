"""Push from the daemon: the controls the page's push routes call, and the send on an arrival.

Two small pieces around :class:`embodiment.push.service.PushService`, which this module does
not change:

* :func:`push_controls` binds the three controls of the guarded routes (``/api/push/key``,
  ``/subscribe``, ``/unsubscribe``) to a service. An answer is ``{"ok": True, ...}`` or
  ``{"ok": False, "code", "http_status"}``, and never holds an endpoint or a key but the
  public one.
* :class:`ArrivalPush` is the seam the daemon's publish calls. A new arrival of level normal
  or urgent becomes one push carrying its level and the count of arrivals not yet seen; a
  quiet one, and an arrival that is only being marked seen, send none. The call only puts the
  event in a bounded queue: the send runs on one worker thread of its own, so it never waits
  on a person's turn or on the inlet's request thread, and nothing it does raises into them.

Degradations are recorded once per code through ``record(code, reason)``; the counters are in
:meth:`ArrivalPush.status`. No endpoint, key or payload is ever in a reason or a status.
"""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from embodiment.push.service import NORMAL, URGENT, PushService
from embodiment.push.subscriptions import REFUSE_FULL, REFUSE_SAVE

ARRIVAL_EVENT = "arrival"
#: The queue holds this many arrivals waiting for the worker; a burst past it is counted.
QUEUE_BOUND = 64

#: Degradation codes this module records (a release task declares them).
PUSH_SEND_FAILED_CODE = "push-send-failed"
PUSH_QUEUE_FULL_CODE = "push-queue-full"
PUSH_WORKER_FAILED_CODE = "push-worker-failed"
#: The refusals of the routes' controls.
PUSH_NO_KEY_CODE = "push-no-key"
PUSH_BAD_BODY_CODE = "push-bad-body"
PUSH_SAVE_FAILED_CODE = "push-save-failed"

_STATUS_OF_REFUSAL = {REFUSE_FULL: 409, REFUSE_SAVE: 503}
_BAD_REQUEST = 400
_UNAVAILABLE = 503
_STOP = object()

Record = Callable[[str, str], None]


def _refusal(code: str, status: int) -> dict[str, Any]:
    return {"ok": False, "code": code, "http_status": status}


def push_controls(service: Optional[PushService]) -> dict[str, Any]:
    """The ``Controls`` fields the push routes call; none when push is off."""
    if service is None:
        return {}

    def key() -> dict[str, Any]:
        public = service.public_key()
        if not public:
            return _refusal(PUSH_NO_KEY_CODE, _UNAVAILABLE)
        return {"ok": True, "public_key": public}

    def subscribe(raw: Any) -> dict[str, Any]:
        added = service.subscribe(raw)
        if not added.ok or added.subscription is None:
            code = added.refusal or PUSH_BAD_BODY_CODE
            return _refusal(code, _STATUS_OF_REFUSAL.get(code, _BAD_REQUEST))
        return {"ok": True, "id": added.subscription.sub_id}

    def unsubscribe(endpoint: Any) -> dict[str, Any]:
        # A subscription already gone is the state asked for: the answer is still ok.
        return {"ok": True, "removed": service.unsubscribe(endpoint)}

    return {"push_key": key, "push_subscribe": subscribe, "push_unsubscribe": unsubscribe}


class ArrivalPush:
    """Send one push for a new arrival that is not quiet. Total: it never raises."""

    def __init__(
        self,
        service: PushService,
        unseen: Callable[[], int],
        record: Record,
        *,
        bound: int = QUEUE_BOUND,
    ) -> None:
        self._service = service
        self._unseen = unseen
        self._record = record
        self._queue: "queue.Queue[Any]" = queue.Queue(maxsize=bound)
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.queued = 0
        self.dropped_full = 0
        self.skipped_quiet = 0
        self.skipped_seen = 0
        self.worker_failures = 0

    @property
    def service(self) -> PushService:
        return self._service

    # -- the seam the daemon's publish calls -------------------------------------------
    def on_publish(self, kind: str, data: Any) -> None:
        """Called for every published event; only a new, unseen arrival of level normal or
        urgent is queued. Never raises, never waits."""
        try:
            if kind != ARRIVAL_EVENT or not isinstance(data, dict) or data.get("seen"):
                return
            level = data.get("level")
            if level not in (NORMAL, URGENT):
                self.skipped_quiet += 1
                return
            self._enqueue(level)
        except Exception as exc:  # noqa: BLE001  # the publish is a person's path: never raise
            self._failed(PUSH_WORKER_FAILED_CODE, type(exc).__name__)

    def _enqueue(self, level: str) -> None:
        self._ensure_worker()
        try:
            self._queue.put_nowait(level)
        except queue.Full:
            self.dropped_full += 1
            self._record(PUSH_QUEUE_FULL_CODE, "arrivals came faster than pushes were sent")
            return
        self.queued += 1

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._work, name="push-arrivals", daemon=True)
            self._thread.start()

    # -- the worker -----------------------------------------------------------------------
    def _work(self) -> None:
        while True:
            level = self._queue.get()
            try:
                if level is _STOP:
                    return
                self.send(level)
            finally:
                self._queue.task_done()

    def send(self, level: str) -> None:
        """One push now, with the count of unseen arrivals read at this moment. Never raises."""
        try:
            count = int(self._unseen())
            if count < 1:  # the operator has seen it already: nothing is waiting
                self.skipped_seen += 1
                return
            result = self._service.notify(level, count)
            if result.failed:
                self._record(PUSH_SEND_FAILED_CODE, f"{result.failed} push(es) were not accepted")
        except Exception as exc:  # noqa: BLE001  # a send's fault is counted, never raised
            self._failed(PUSH_WORKER_FAILED_CODE, type(exc).__name__)

    def _failed(self, code: str, what: str) -> None:
        self.worker_failures += 1
        try:
            self._record(code, f"a push could not be prepared ({what})")
        except Exception:  # noqa: BLE001  # the ledger's own fault must not reach the caller
            self.worker_failures += 1

    def drain(self, timeout_s: float = 5.0) -> bool:
        """Wait until the queue is empty and the worker idle (tests, and a clean stop)."""
        done = threading.Event()
        threading.Thread(target=lambda: (self._queue.join(), done.set()), daemon=True).start()
        return done.wait(timeout_s)

    def stop(self) -> None:
        """Ask the worker to end after what it holds. Never blocks."""
        try:
            self._queue.put_nowait(_STOP)
        except queue.Full:
            self.dropped_full += 1

    def status(self) -> dict[str, Any]:
        service = self._service
        return {
            "enabled": True,
            "subscriptions": len(service.subscriptions.all()),
            "queued": self.queued,
            "dropped_full": self.dropped_full,
            "skipped_quiet": self.skipped_quiet,
            "skipped_seen": self.skipped_seen,
            "worker_failures": self.worker_failures,
            "sent": service.sent_total,
            "failed": service.failed_total,
            "removed": service.removed_total,
            "skipped": service.skipped_total,
            "regenerations": service.regenerations,
        }


def off_status(reason: str) -> dict[str, Any]:
    """``status()["push"]`` when push is not on: say why, never raise."""
    return {"enabled": False, "reason": reason}


def public_subject(public_hostname: Optional[str]) -> Optional[str]:
    """The VAPID subject: the page's own https origin, from the configured public host."""
    host = (public_hostname or "").strip().lower()
    return f"https://{host}" if host else None


def open_push(
    state_dir: Any,
    public_hostname: Optional[str],
    unseen: Optional[Callable[[], int]],
    record: Record,
) -> Optional[ArrivalPush]:
    """The push seam for this daemon, or ``None`` (no public host, no arrivals store, or the
    state could not be opened). A service worker needs a secure origin, so a daemon with no
    public hostname has no push."""
    subject = public_subject(public_hostname)
    if subject is None or unseen is None or not state_dir:
        return None
    try:
        service = PushService.open(Path(state_dir), subject)
    except Exception as exc:  # noqa: BLE001  # no push is a degradation, not a crash
        record(PUSH_WORKER_FAILED_CODE, f"push could not be opened ({type(exc).__name__})")
        return None
    return ArrivalPush(service, unseen, record)
