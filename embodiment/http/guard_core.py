"""The guard: one request in, one decision out."""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from embodiment.http.guard_checks import _GuardChecks
from embodiment.http.guard_constants import (
    _REASONS,
    INLET_CREDENTIAL_SHARED_CODE,
    REFUSED_MALFORMED_HEADER_CODE,
)
from embodiment.http.guard_types import (
    AssertionVerifier,
    GuardConfig,
    GuardDecision,
    HeaderSource,
    refusing_assertion_verifier,
)
from embodiment.safe_reason import describe_exception


class Guard(_GuardChecks):
    """The policy, with the Access verifier and the degradation sink injected.

    Never raises, never blocks, holds no state but counters. ``on_degrade`` is
    called ``(code, reason)`` when a *configuration* fault is what refused the
    request — a missing verifier, a verifier that blew up — not on an ordinary
    refusal, which is the guard working rather than degrading.
    """

    def __init__(
        self,
        config: GuardConfig,
        *,
        assertion_verifier: Optional[AssertionVerifier] = None,
        on_degrade: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._config = config
        self._verifier: AssertionVerifier = assertion_verifier or refusing_assertion_verifier
        #: Only an INJECTED verifier lets an assertion replace the secret. With
        #: none (the Access env unset) the guard is byte-identical to pre-t7.
        self._access_replaces_secret = assertion_verifier is not None
        #: Edge state for recording an Access outage once per transition (C3).
        self._access_down = False
        self._on_degrade = on_degrade
        self._secret = config.install_secret or ""
        inlet = config.inlet_credential or ""
        self._inlet_shared = bool(inlet) and inlet == self._secret
        #: A credential equal to the install secret would let the install
        #: secret open the inlet; the inlet is closed instead, and says so.
        self._inlet = "" if self._inlet_shared else inlet
        hosts = set(config.allowed_hosts or frozenset())
        public = (config.public_hostname or "").strip().lower()
        self._public_hostname = public
        if public:
            hosts.add(public)
        self._allowed_hosts = frozenset(hosts)
        self._allowed_origins = frozenset(
            origin.strip().rstrip("/").lower() for origin in (config.allowed_origins or ())
        )
        #: Counted so a host can see a broken hook rather than infer it.
        self.hook_errors = 0
        #: Requests refused 503 because the Access keys were unavailable.
        self.access_unavailable = 0
        #: Access decisions on the public Host: admitted, and refused per code.
        #: Counters only - no token, no email, no request bytes (C3, t5).
        self._counter_lock = threading.Lock()
        self._access_admitted = 0
        self._access_refused: dict[str, int] = {}
        if self._inlet_shared:
            self._degrade(INLET_CREDENTIAL_SHARED_CODE, _REASONS[INLET_CREDENTIAL_SHARED_CODE])

    def status(self) -> dict[str, Any]:
        """Access counters for the host's status: mode, admitted, refused per code.

        ``mode`` is ``access`` when an assertion verifier is wired (the Access
        env is set) and ``off`` otherwise. A server merging this into its own
        status reads ``guard.status()``; the dict holds no secret.
        """
        with self._counter_lock:
            refused = dict(self._access_refused)
            admitted = self._access_admitted
        return {
            "access": {
                "mode": "access" if self._access_replaces_secret else "off",
                "admitted": admitted,
                "refused_by_code": refused,
            }
        }

    def _count_access(self, decision: GuardDecision) -> GuardDecision:
        with self._counter_lock:
            if decision.allowed:
                self._access_admitted += 1
            else:
                code = decision.code or "refused"
                self._access_refused[code] = self._access_refused.get(code, 0) + 1
        return decision

    @property
    def config(self) -> GuardConfig:
        return self._config

    @property
    def public_hostname(self) -> str:
        return self._public_hostname

    def _degrade(self, code: str, reason: str) -> None:
        if self._on_degrade is None:
            return
        try:
            self._on_degrade(code, reason)
        except Exception as exc:  # noqa: BLE001  # a broken sink is counted, not raised
            del exc
            self.hook_errors += 1

    @staticmethod
    def _refuse(code: str, status: int) -> GuardDecision:
        return GuardDecision(
            allowed=False,
            guarded=True,
            status=status,
            code=code,
            reason=_REASONS.get(code, "refused"),
        )

    def check(self, method: str, path: str, headers: HeaderSource) -> GuardDecision:
        """The verdict for one request. Never raises, whatever it is handed."""
        try:
            return self._check(method, path, headers)
        except Exception as exc:  # noqa: BLE001  # a guard that can crash is a guard that opens
            self._degrade(
                REFUSED_MALFORMED_HEADER_CODE,
                f"the guard could not evaluate the request: {describe_exception(exc)}",
            )
            return self._refuse(REFUSED_MALFORMED_HEADER_CODE, 400)
