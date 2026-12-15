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

Push is off unless the operator turns it on (owner decision, 2026-12-15: every D5 lane is
off until turned on). It needs both its own switch, :data:`ENV_WEB_PUSH`, and the public
hostname (a service worker needs a secure origin). The public hostname alone does not arm it:
the live unit sets that for the page. :func:`off_reason` says which is missing, and
:func:`off_status` is ``status()["push"]`` while push is off.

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

#: The switch. Off when unset; ``on`` (also ``1``, ``true``, ``yes``) turns it on, the words
#: of ``EMBODIMENT_PROACTIVE_TURNS``. Any other value is off and shows as ``switch_valid`` false.
ENV_WEB_PUSH = "EMBODIMENT_WEB_PUSH"
#: The public hostname push also needs (``--public-hostname`` sets the same).
ENV_PUBLIC_HOSTNAME = "EMBODIMENT_PUBLIC_HOSTNAME"
_ON_WORDS = frozenset({"1", "true", "yes", "on"})
_OFF_WORDS = frozenset({"0", "off", "false", "no"})
#: What turns push on, as ``status()["push"]["turn_on_with"]`` says it.
TURN_ON_WITH = f"{ENV_WEB_PUSH}=on and {ENV_PUBLIC_HOSTNAME} set"
#: Why push is off, in ``status()["push"]["reason"]``.
OFF_SWITCH = "switch-off"
OFF_SWITCH_INVALID = "switch-invalid"
OFF_NO_HOSTNAME = "no-public-hostname"
OFF_NO_STORE = "no-arrivals-store"
OFF_NOT_OPENED = "not-opened"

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
        self.dropped_closed = 0
        self._stopped = False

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
        if not self._ensure_worker():  # the daemon is closing: no worker starts again
            self.dropped_closed += 1
            return
        try:
            self._queue.put_nowait(level)
        except queue.Full:
            self.dropped_full += 1
            self._record(PUSH_QUEUE_FULL_CODE, "arrivals came faster than pushes were sent")
            return
        self.queued += 1

    def _ensure_worker(self) -> bool:
        """A live worker, started if need be; ``False`` once :meth:`stop` was called."""
        with self._lock:
            if self._stopped:
                return False
            if self._thread is not None and self._thread.is_alive():
                return True
            self._thread = threading.Thread(target=self._work, name="push-arrivals", daemon=True)
            self._thread.start()
            return True

    # -- the worker -----------------------------------------------------------------------
    def _work(self) -> None:
        """Send each queued level until the stop marker, or, once stopped, until the queue is
        empty (a full queue had no room for the marker)."""
        while True:
            level = self._queue.get()
            try:
                if level is _STOP:
                    return
                self.send(level)
            finally:
                self._queue.task_done()
            with self._lock:
                if self._stopped and self._queue.empty():
                    return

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

    def stop(self, deadline: float = 0.0) -> bool:
        """Ask the worker to end after what it holds and wait for it within *deadline*
        (the daemon's ordered shutdown). Never waits longer, never raises; ``True`` when no
        worker is left running. No worker starts after it."""
        with self._lock:
            self._stopped = True
            thread = self._thread
        if thread is None or not thread.is_alive():
            return True
        try:
            self._queue.put_nowait(_STOP)
        except queue.Full:
            pass  # the worker holds items: it ends on its own once they are sent (see _work)
        thread.join(max(0.0, float(deadline)))
        return not thread.is_alive()

    def status(self) -> dict[str, Any]:
        service = self._service
        return {
            "enabled": True,
            "switch": ENV_WEB_PUSH,
            "switch_valid": True,
            "subscriptions": len(service.subscriptions.all()),
            "queued": self.queued,
            "dropped_full": self.dropped_full,
            "skipped_quiet": self.skipped_quiet,
            "skipped_seen": self.skipped_seen,
            "worker_failures": self.worker_failures,
            "dropped_closed": self.dropped_closed,
            "sent": service.sent_total,
            "failed": service.failed_total,
            "removed": service.removed_total,
            "skipped": service.skipped_total,
            "regenerations": service.regenerations,
            # reads of the key or subscriptions file that failed for a passing reason:
            # nothing was moved or made (review S3 of PR 133)
            "read_failures": service.keys.read_failures + service.subscriptions.read_failures,
        }


def push_switch(value: Optional[str]) -> bool:
    """:data:`ENV_WEB_PUSH` read as the switch: off unless it says on. Unknown is off."""
    return str(value or "").strip().lower() in _ON_WORDS


def push_switch_valid(value: Optional[str]) -> bool:
    """Whether the setting is unset or a word it knows (on or off)."""
    word = str(value or "").strip().lower()
    return not word or word in _ON_WORDS or word in _OFF_WORDS


def missing_settings(switch_on: bool, public_hostname: Optional[str]) -> list[str]:
    """The settings push still needs, by name; empty when both are set."""
    missing = [] if switch_on else [ENV_WEB_PUSH]
    if public_subject(public_hostname) is None:
        missing.append(ENV_PUBLIC_HOSTNAME)
    return missing


def off_reason(
    switch_on: bool, switch_valid: bool, public_hostname: Optional[str], has_store: bool
) -> Optional[str]:
    """Why push is off, or ``None`` when everything it needs is set."""
    if not switch_on:
        return OFF_SWITCH if switch_valid else OFF_SWITCH_INVALID
    if public_subject(public_hostname) is None:
        return OFF_NO_HOSTNAME
    return None if has_store else OFF_NO_STORE


def off_status(
    reason: str, *, switch_valid: bool = True, missing: Optional[list[str]] = None
) -> dict[str, Any]:
    """``status()["push"]`` when push is not on: say plainly why, and what turns it on."""
    return {
        "enabled": False,
        "reason": reason,
        "switch": ENV_WEB_PUSH,
        "switch_valid": switch_valid,
        "default": "off",
        "missing": list(missing or []),
        "turn_on_with": TURN_ON_WITH,
    }


def public_subject(public_hostname: Optional[str]) -> Optional[str]:
    """The VAPID subject: the page's own https origin, from the configured public host."""
    host = (public_hostname or "").strip().lower()
    return f"https://{host}" if host else None


def open_push(
    state_dir: Any,
    public_hostname: Optional[str],
    unseen: Optional[Callable[[], int]],
    record: Record,
    *,
    switch_on: bool,
) -> Optional[ArrivalPush]:
    """The push seam for this daemon, or ``None`` (the switch off, no public host, no arrivals
    store, or the state could not be opened). Nothing is opened or written while the switch is
    off. A service worker needs a secure origin, so a daemon with no public hostname has no
    push."""
    subject = public_subject(public_hostname)
    if not switch_on or subject is None or unseen is None or not state_dir:
        return None
    try:
        service = PushService.open(Path(state_dir), subject)
    except Exception as exc:  # noqa: BLE001  # no push is a degradation, not a crash
        record(PUSH_WORKER_FAILED_CODE, f"push could not be opened ({type(exc).__name__})")
        return None
    return ArrivalPush(service, unseen, record)
