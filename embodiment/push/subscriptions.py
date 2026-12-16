"""The subscriptions: the browsers that asked for a push, one 0600 file.

A subscription is what the browser's push manager gave the page: an ``endpoint`` (an https
address at the browser vendor's push service) and two keys. It is created only through
:meth:`SubscriptionStore.add`, which the daemon calls from a route that passed the guard (a
later task). It is removed by the page, or when the push service says it is gone.

An endpoint is a capability to send to that browser, so it is kept out of ``repr``, out of
every view (a view has the host and a short id) and out of every refusal.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from embodiment.push._files import FileUnavailable, read_versioned, write_versioned

SUBSCRIPTIONS_NAME = "push-subscriptions.json"
FORMAT_VERSION = 1
_FIELD = "subscriptions"

#: A person has a few devices; past this a new subscription is refused.
MAX_SUBSCRIPTIONS = 20
MAX_ENDPOINT_CHARS = 2048
MAX_KEY_CHARS = 256
_BASE64URL = re.compile(r"[A-Za-z0-9_\-]+={0,2}")

REFUSE_ENDPOINT = "push-refused-bad-endpoint"
REFUSE_KEYS = "push-refused-bad-keys"
REFUSE_FULL = "push-refused-too-many"
REFUSE_SAVE = "push-refused-save-failed"


@dataclass(frozen=True)
class Subscription:
    """One subscription. The endpoint and the keys are not in ``repr``."""

    endpoint: str = field(repr=False)
    p256dh: str = field(repr=False)
    auth: str = field(repr=False)
    added_at: float = 0.0

    @property
    def sub_id(self) -> str:
        return hashlib.sha256(self.endpoint.encode("utf-8")).hexdigest()[:12]

    def info(self) -> dict[str, Any]:
        """The shape pywebpush takes. Only for the sender; never log it."""
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}

    def view(self) -> dict[str, Any]:
        """Safe to log or return: the push service's host and a short id, nothing else."""
        return {
            "id": self.sub_id,
            "host": urlsplit(self.endpoint).hostname,
            "added_at": self.added_at,
        }


@dataclass(frozen=True)
class AddResult:
    ok: bool
    refusal: Optional[str] = None
    subscription: Optional[Subscription] = None


#: The browser vendors' push services: an endpoint's host must be one of these, exactly or,
#: where marked, as a subdomain. Checked on 2026-12-13; re-check when a browser changes.
#: - Mozilla (Firefox): autopush's production endpoint, "https://updates.push.services.
#:   mozilla.com/", as autopush.readthedocs.io lists it (read that day).
#: - Google (Chrome, and Chromium browsers on FCM): fcm.googleapis.com, the host of the
#:   endpoints Chrome hands out (/fcm/send/..., /wp/...). The FCM and web.dev pages read that
#:   day do not name the host; it is taken from the endpoints themselves.
#: - Apple (Safari): web.push.apple.com, the host of Safari's endpoints; Apple's page on web
#:   push (developer.apple.com, "Sending web push notifications in web apps and browsers")
#:   says to allow push.apple.com hosts, but it could not be read without a browser that day.
#: - Microsoft (Edge on Windows): subdomains of notify.windows.com, the Windows Push
#:   Notification Services hosts (wns2-<region>.notify.windows.com); from the WNS
#:   documentation, not re-read that day.
PUSH_HOSTS = (
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    "web.push.apple.com",
)
#: Hosts whose subdomains (and only those) are push services.
PUSH_HOST_SUFFIXES = ("notify.windows.com",)


def _push_host(host: str) -> bool:
    """One of the push services' hosts, exactly, or a subdomain of a listed suffix."""
    return host in PUSH_HOSTS or any(host.endswith("." + suffix) for suffix in PUSH_HOST_SUFFIXES)


def endpoint_refusal(endpoint: Any) -> Optional[str]:
    """Why an endpoint is refused, or None: https only, a push service's host (no trailing
    dot), the default port, no credentials and no fragment."""
    if not isinstance(endpoint, str) or not 0 < len(endpoint) <= MAX_ENDPOINT_CHARS:
        return REFUSE_ENDPOINT
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return REFUSE_ENDPOINT
    host = parts.hostname or ""
    if parts.scheme != "https" or port is not None or "@" in parts.netloc or parts.fragment:
        return REFUSE_ENDPOINT
    return None if _push_host(host) else REFUSE_ENDPOINT


def _key_ok(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) <= MAX_KEY_CHARS and bool(_BASE64URL.fullmatch(value))
    )


def parse_subscription(raw: Any, now: float) -> tuple[Optional[Subscription], Optional[str]]:
    """Validate what the page sent. Returns ``(subscription, None)`` or ``(None, refusal)``."""
    if not isinstance(raw, dict):
        return None, REFUSE_ENDPOINT
    refusal = endpoint_refusal(raw.get("endpoint"))
    if refusal:
        return None, refusal
    keys = raw.get("keys")
    if not isinstance(keys, dict) or not (
        _key_ok(keys.get("p256dh")) and _key_ok(keys.get("auth"))
    ):
        return None, REFUSE_KEYS
    return Subscription(raw["endpoint"], keys["p256dh"], keys["auth"], now), None


class _NotRead(dict):  # type: ignore[type-arg]
    """The subscriptions of a read that failed for a passing reason: empty, never cached and
    never saved."""


class SubscriptionStore:
    """The subscriptions, kept across restarts. Never raises."""

    def __init__(self, path: Any, clock: Callable[[], float] = time.time) -> None:
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.Lock()
        self._subs: Optional[dict[str, Subscription]] = None
        self.save_failures = 0
        self.unreadable = 0
        #: Reads that failed for a passing reason: nothing moved (review S3 of PR 133).
        self.read_failures = 0

    def _load(self) -> dict[str, Subscription]:
        """The subscriptions, read once. A read that failed for a passing reason is an empty
        :class:`_NotRead` for this call: never cached and never saved over the file."""
        if self._subs is not None:
            return self._subs
        try:
            stored, moved = read_versioned(self._path, FORMAT_VERSION, _FIELD)
        except FileUnavailable:
            self.read_failures += 1
            return _NotRead()
        self.unreadable += 1 if moved else 0
        subs: dict[str, Subscription] = {}
        for rec in stored if isinstance(stored, list) else []:
            added = rec.get("added_at") if isinstance(rec, dict) else None
            if not isinstance(added, (int, float)) or isinstance(added, bool):
                continue
            sub, _ = parse_subscription(rec, float(added))
            if sub is not None:
                subs[sub.endpoint] = sub
        self._subs = subs
        return subs

    def _save(self, subs: dict[str, Subscription]) -> bool:
        if isinstance(subs, _NotRead):
            return False  # the file was not read: writing would replace what it holds
        records = [{**s.info(), "added_at": s.added_at} for s in subs.values()]
        if write_versioned(self._path, FORMAT_VERSION, _FIELD, records):
            return True
        self.save_failures += 1
        return False

    def add(self, raw: Any) -> AddResult:
        """Add (or refresh) a subscription. The refusal is a code, never the endpoint."""
        sub, refusal = parse_subscription(raw, self._clock())
        if sub is None:
            return AddResult(False, refusal)
        with self._lock:
            subs = self._load()
            if sub.endpoint not in subs and len(subs) >= MAX_SUBSCRIPTIONS:
                return AddResult(False, REFUSE_FULL)
            before = dict(subs)
            subs[sub.endpoint] = sub
            if not self._save(subs):
                self._keep(subs, before)
                return AddResult(False, REFUSE_SAVE)
        return AddResult(True, subscription=sub)

    def remove(self, endpoint: Any) -> bool:
        """Remove by endpoint. True when one was removed and the removal is saved."""
        with self._lock:
            subs = self._load()
            if not isinstance(endpoint, str) or endpoint not in subs:
                return False
            before = dict(subs)
            del subs[endpoint]
            if not self._save(subs):
                self._keep(subs, before)
                return False
        return True

    def _keep(self, subs: dict[str, Subscription], before: dict[str, Subscription]) -> None:
        """After a save that failed: the state before it, unless the file was never read
        (then nothing is cached, so the next call reads the file again)."""
        if not isinstance(subs, _NotRead):
            self._subs = before

    def all(self) -> list[Subscription]:
        with self._lock:
            return list(self._load().values())

    def views(self) -> list[dict[str, Any]]:
        return [s.view() for s in self.all()]
