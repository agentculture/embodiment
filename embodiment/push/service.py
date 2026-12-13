"""The push service: the module's front for the daemon (obligation o11, claims c50, c85).

``PushService.notify(level, count)`` sends one push to every subscription. The payload is a
level and a count and nothing else, and a quiet arrival sends none, so nothing about an
arrival's text can leave the machine through this module: the function does not take any.
The page reads the arrival from Gwen after it opens, through the guard.

A subscription the push service reports gone (404 or 410) is removed. Failures are values
and counters, never exceptions, and nothing is logged.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from embodiment.push.keys import VAPID_NAME, VapidKeys
from embodiment.push.sender import WebPushSender
from embodiment.push.subscriptions import SUBSCRIPTIONS_NAME, AddResult, SubscriptionStore

#: The levels of an arrival (the same words as ``embodiment.arrivals.store``).
QUIET, NORMAL, URGENT = "quiet", "normal", "urgent"
#: The Urgency header the push service sees, per level that sends at all.
URGENCY = {NORMAL: "normal", URGENT: "high"}
GONE = (404, 410)
#: The push service refuses a subscription bound to another key: it is removed too.
FORBIDDEN = 403
#: What one send came to.
SENT, FAILED, REMOVED = "sent", "failed", "removed"
MAX_COUNT = 9999

SKIP_QUIET = "push-skipped-quiet"
SKIP_LEVEL = "push-skipped-bad-level"
SKIP_COUNT = "push-skipped-bad-count"
SKIP_SUBJECT = "push-skipped-bad-subject"
SKIP_KEY = "push-skipped-no-key"
SKIP_NONE = "push-skipped-no-subscription"

Sender = Callable[[dict[str, Any], str, str, str], Optional[int]]


@dataclass(frozen=True)
class NotifyResult:
    """What one ``notify`` did. Counts only: no endpoint, no payload."""

    sent: int = 0
    failed: int = 0
    removed: int = 0
    skipped: Optional[str] = None


def payload_for(level: str, count: int) -> str:
    """The whole payload of a push: the level and the count."""
    return json.dumps({"level": level, "count": count}, separators=(",", ":"), sort_keys=True)


def _subject_ok(subject: Any) -> bool:
    if not isinstance(subject, str) or len(subject) > 512:
        return False
    parts = urlsplit(subject)
    return (parts.scheme == "https" and bool(parts.hostname)) or (
        parts.scheme == "mailto" and bool(parts.path)
    )


class PushService:
    """Signing key, subscriptions and the send. Never raises for a send."""

    def __init__(
        self,
        keys: VapidKeys,
        subscriptions: SubscriptionStore,
        subject: str,
        sender: Optional[Sender] = None,
    ) -> None:
        self.keys = keys
        self.subscriptions = subscriptions
        self._subject = subject
        self._sender: Sender = sender or WebPushSender(keys.private_pem)
        self.sent_total = 0
        self.failed_total = 0
        self.removed_total = 0
        self.skipped_total = 0
        self.removed_forbidden = 0
        #: Times a new key replaced one that subscriptions were made against.
        self.regenerations = 0
        remaining = subscriptions.all()
        # A new key cannot send to subscriptions made against the old one: a file set
        # aside, or a key that had to be made while subscriptions remain (a missing file).
        if remaining and (keys.regenerated or keys.made):
            self.regenerations += 1
            for sub in remaining:
                subscriptions.remove(sub.endpoint)

    def __repr__(self) -> str:
        return f"PushService(keys={self.keys!r}, subscriptions={len(self.subscriptions.all())})"

    @classmethod
    def open(cls, state_dir: Any, subject: str, sender: Optional[Sender] = None) -> "PushService":
        """Open the two files under ``state_dir``. ``subject`` is the VAPID subject: the page's
        own https origin (the probe's choice) or a ``mailto:`` address; it is never hard-coded."""
        directory = Path(state_dir)
        return cls(
            VapidKeys(directory / VAPID_NAME),
            SubscriptionStore(directory / SUBSCRIPTIONS_NAME),
            subject,
            sender,
        )

    # -- for the routes (a later task binds them, behind the guard) --------------------
    def public_key(self) -> Optional[str]:
        """What the page passes as ``applicationServerKey``."""
        return self.keys.public_key()

    def subscribe(self, raw: Any) -> AddResult:
        return self.subscriptions.add(raw)

    def unsubscribe(self, endpoint: Any) -> bool:
        return self.subscriptions.remove(endpoint)

    # -- the send ------------------------------------------------------------------------
    def _skip(self, reason: str) -> NotifyResult:
        self.skipped_total += 1
        return NotifyResult(skipped=reason)

    def _refusal(self, level: Any, count: Any) -> Optional[str]:
        if not isinstance(level, str):
            return SKIP_LEVEL
        if level == QUIET:
            return SKIP_QUIET
        if level not in URGENCY:
            return SKIP_LEVEL
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return SKIP_COUNT
        if not _subject_ok(self._subject):
            return SKIP_SUBJECT
        return SKIP_KEY if not self.keys.ok else None

    def notify(self, level: str, count: int) -> NotifyResult:
        """Send ``{level, count}`` to every subscription; none for a quiet arrival. Total:
        a bad input is a skip and a sender that raises is a counted failure."""
        reason = self._refusal(level, count)
        if reason:
            return self._skip(reason)
        subs = self.subscriptions.all()
        if not subs:
            return self._skip(SKIP_NONE)
        payload = payload_for(level, min(count, MAX_COUNT))
        outcomes = [self._send_one(sub, payload, URGENCY[level]) for sub in subs]
        sent, failed, removed = (outcomes.count(word) for word in (SENT, FAILED, REMOVED))
        self.sent_total += sent
        self.failed_total += failed
        self.removed_total += removed
        return NotifyResult(sent=sent, failed=failed, removed=removed)

    def _send_one(self, sub: Any, payload: str, urgency: str) -> str:
        """``sent``, ``removed`` (gone, or bound to another key) or ``failed``."""
        try:
            status = self._sender(sub.info(), payload, self._subject, urgency)
        except Exception:  # noqa: BLE001  # an injected sender's fault is a counted failure
            return FAILED
        if isinstance(status, int) and 200 <= status < 300:
            return SENT
        if status in GONE or status == FORBIDDEN:
            if not self.subscriptions.remove(sub.endpoint):
                return FAILED
            self.removed_forbidden += int(status == FORBIDDEN)
            return REMOVED
        return FAILED
