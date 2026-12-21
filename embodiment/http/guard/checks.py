"""The guard's request checks, as a mixin of :class:`embodiment.http.guard.core.Guard`."""

from __future__ import annotations

import hmac
from typing import Optional

from embodiment.http.guard.constants import (
    _ACCESS_FORBIDDEN_CODES,
    _REASONS,
    ACCESS_ASSERTION_HEADER,
    ACCESS_UNAVAILABLE_CODE,
    ACCESS_VERIFIER_MISSING_CODE,
    ADMITTED_BY_ACCESS,
    AUTHORIZATION_SCHEME,
    INLET_ROUTE,
    REFUSED_ACCESS_MISSING_CODE,
    REFUSED_ACCESS_VERIFIER_FAILED_CODE,
    REFUSED_ACCESS_WITHOUT_ORIGIN_CODE,
    REFUSED_COOKIE_WITHOUT_ORIGIN_CODE,
    REFUSED_DUPLICATE_HEADER_CODE,
    REFUSED_HOST_CODE,
    REFUSED_INLET_CREDENTIAL_CODE,
    REFUSED_INLET_HOST_CODE,
    REFUSED_MALFORMED_HEADER_CODE,
    REFUSED_ORIGIN_CODE,
    REFUSED_SECRET_CODE,
    SAME_ORIGIN_SITE,
    SEC_FETCH_SITE_HEADER,
    SECRET_COOKIE_NAME,
    SENSITIVE_HEADERS,
)
from embodiment.http.guard.types import (
    _ALLOWED,
    _ALLOWED_INLET,
    _ALLOWED_UNGUARDED,
    AssertionResult,
    GuardDecision,
    HeaderSource,
    _cookie_value,
    _header_pairs,
    _hostname_of,
    _is_clean,
    _route_of,
    requires_guard,
)
from embodiment.safe_reason import describe_exception


def _admitted_by_access(result: AssertionResult) -> GuardDecision:
    """An Access admission, carrying who and until when when the verifier said.

    Read defensively: a verifier is injected code, so an ``email`` that is not a
    string or an ``expires_at`` that is not a number is dropped, never raised.
    """
    email = getattr(result, "email", "")
    expires = getattr(result, "expires_at", None)
    return GuardDecision(
        allowed=True,
        guarded=True,
        status=200,
        code="",
        reason="",
        admitted_by=ADMITTED_BY_ACCESS,
        identity=email if isinstance(email, str) else "",
        expires_at=(
            float(expires)
            if isinstance(expires, (int, float)) and not isinstance(expires, bool)
            else None
        ),
    )


def _access_reason(code: str) -> str:
    """The fixed reason :mod:`embodiment.http.access` gives *code*, else a generic one.

    Never the verifier's own ``reason``: a verifier is injected code and its
    text may carry request bytes. Imported here, not at module scope, because
    ``access`` imports this module.
    """
    try:
        from embodiment.http.access import REASONS  # pylint: disable=import-outside-toplevel
    except Exception as exc:  # noqa: BLE001  # no access module: the generic reason
        del exc
        return "the Access assertion was refused"
    reason = REASONS.get(code)
    return reason if isinstance(reason, str) else "the Access assertion was refused"


class _GuardChecks:
    """The checks one request goes through, in order."""

    def _check(self, method: str, path: str, headers: HeaderSource) -> GuardDecision:
        if not requires_guard(method, path):
            return _ALLOWED_UNGUARDED

        sensitive = self._sensitive_headers(headers)
        if isinstance(sensitive, GuardDecision):
            return sensitive

        host = _hostname_of(sensitive.get("host", ""))
        if not host or host not in self._allowed_hosts:
            return self._refuse(REFUSED_HOST_CODE, 403)

        origin = sensitive.get("origin", "").strip()
        if origin and origin.rstrip("/").lower() not in self._allowed_origins:
            return self._refuse(REFUSED_ORIGIN_CODE, 403)

        if _route_of(path) == INLET_ROUTE:
            return self._check_inlet(sensitive, host)

        # The header NAME is matched case-insensitively, as every header here
        # is; the VALUE is matched exactly. ``Sec-Fetch-Site`` carries a
        # lowercase token a browser generates, never something a human types,
        # so accepting ``SAME-ORIGIN`` could only ever widen the rule for a
        # client that is not a browser. Found by attacking the round-2 rule:
        # case-folding the value let that through.
        same_origin = sensitive.get(SEC_FETCH_SITE_HEADER, "").strip() == SAME_ORIGIN_SITE

        if self._access_replaces_secret and self._public_hostname and host == self._public_hostname:
            return self._count_access(
                self._check_access(
                    sensitive.get(ACCESS_ASSERTION_HEADER, "").strip(),
                    vouched=bool(origin)
                    or same_origin
                    or self._bearer_matches(sensitive.get("authorization", "")),
                )
            )

        secret_decision = self._check_secret(
            sensitive.get("authorization", ""),
            sensitive.get("cookie", ""),
            origin_present=bool(origin),
            same_origin_metadata=same_origin,
        )
        if secret_decision is not None:
            return secret_decision

        if self._public_hostname and host == self._public_hostname:
            return self._check_assertion(sensitive.get(ACCESS_ASSERTION_HEADER, "").strip())

        return _ALLOWED

    def _check_inlet(self, sensitive: dict[str, str], host: str) -> GuardDecision:
        """The event inlet: its own credential, as a bearer header, and nothing else.

        Not the install secret (it is a wrong credential here), not the cookie
        (a relay is no browser, and an ambient credential has no place on a
        route that starts a turn), not an Access assertion. The public hostname
        is refused outright: the relay reaches the loopback. The ``Host`` and
        ``Origin`` rules already ran, so a rebinding page cannot reach this.
        """
        if self._public_hostname and host == self._public_hostname:
            return self._refuse(REFUSED_INLET_HOST_CODE, 403)
        scheme, _, presented = sensitive.get("authorization", "").partition(" ")
        if scheme.strip().lower() == AUTHORIZATION_SCHEME and self._matches_inlet(
            presented.strip()
        ):
            return _ALLOWED_INLET
        return self._refuse(REFUSED_INLET_CREDENTIAL_CODE, 401)

    def _matches_inlet(self, candidate: str) -> bool:
        """Constant-time comparison against the inlet credential, on bytes."""
        return bool(self._inlet and candidate) and hmac.compare_digest(
            candidate.encode("utf-8", "surrogateescape"),
            self._inlet.encode("utf-8", "surrogateescape"),
        )

    def _sensitive_headers(self, headers: HeaderSource) -> dict[str, str] | GuardDecision:
        """One value per :data:`SENSITIVE_HEADERS` name, or the refusal.

        A name presented with two DIFFERENT values is request smuggling and is
        refused before anything else is looked at; an identical repeat is not
        (the set collapses it). A value with a control/format character or an
        absurd length is refused next, before any value is interpreted.
        """
        seen: dict[str, set[str]] = {}
        for name, value in _header_pairs(headers):
            if name in SENSITIVE_HEADERS:
                seen.setdefault(name, set()).add(value)
        if any(len(values) > 1 for values in seen.values()):
            return self._refuse(REFUSED_DUPLICATE_HEADER_CODE, 400)
        if any(not _is_clean(name, next(iter(values))) for name, values in seen.items()):
            return self._refuse(REFUSED_MALFORMED_HEADER_CODE, 400)
        return {name: next(iter(values)) for name, values in seen.items()}

    def _matches_secret(self, candidate: str) -> bool:
        """Constant-time comparison against the install secret.

        Bytes, not str: ``compare_digest`` on two ``str`` raises ``TypeError``
        when either side is non-ASCII, and check()'s catch-all would then log an
        ordinary wrong password as a malformed-header degradation — or, with a
        non-ASCII secret, refuse the secret's own holder on every request
        (finding 9).
        """
        return bool(self._secret and candidate) and hmac.compare_digest(
            candidate.encode("utf-8", "surrogateescape"),
            self._secret.encode("utf-8", "surrogateescape"),
        )

    def _bearer_matches(self, authorization: str) -> bool:
        """Whether ``Authorization: Bearer <secret>`` carries the install secret."""
        scheme, _, presented = authorization.partition(" ")
        if scheme.strip().lower() != AUTHORIZATION_SCHEME:
            return False
        return self._matches_secret(presented.strip())

    def _check_secret(
        self,
        authorization: str,
        cookie: str,
        *,
        origin_present: bool,
        same_origin_metadata: bool,
    ) -> Optional[GuardDecision]:
        """``None`` when the credential is good; a refusal otherwise.

        A bearer credential needs nothing else: it cannot be attached to a
        request by a cross-site page, because a page cannot set a header on a
        request it did not author. A cookie credential can, so it needs the
        browser to vouch for the request — an allow-listed ``Origin`` (already
        checked by the caller, which is why only its *presence* arrives here)
        or ``Sec-Fetch-Site: same-origin``.
        """
        if not self._secret:
            return self._refuse(REFUSED_SECRET_CODE, 401)

        scheme, _, presented = authorization.partition(" ")
        bearer = presented.strip() if scheme.strip().lower() == AUTHORIZATION_SCHEME else ""
        from_cookie = _cookie_value(cookie, SECRET_COOKIE_NAME) if cookie else ""

        for candidate, is_cookie in ((bearer, False), (from_cookie, True)):
            if not candidate:
                continue
            if not self._matches_secret(candidate):
                continue
            if is_cookie and not (origin_present or same_origin_metadata):
                return self._refuse(REFUSED_COOKIE_WITHOUT_ORIGIN_CODE, 403)
            return None
        return self._refuse(REFUSED_SECRET_CODE, 401)

    def _check_access(self, token: str, *, vouched: bool) -> GuardDecision:
        """The public Host with Access configured: the assertion IS the credential.

        The install secret is not required. Order: a missing assertion (401),
        then the CSRF rule — ``vouched`` is an allow-listed ``Origin`` (already
        checked by the caller, so only its presence arrives),
        ``Sec-Fetch-Site: same-origin``, or the correct secret as a bearer
        header (so not the JWT alone) — and only then the verifier, so a
        request nothing vouched for never triggers a JWKS fetch.
        """
        if not token:
            return self._refuse(REFUSED_ACCESS_MISSING_CODE, 401)
        if not vouched:
            return self._refuse(REFUSED_ACCESS_WITHOUT_ORIGIN_CODE, 403)
        return self._check_assertion(token)

    def _access_unavailable(self) -> GuardDecision:
        """503: the keys are unreachable. Recorded on the transition into it."""
        self.access_unavailable += 1
        if not self._access_down:
            self._access_down = True
            self._degrade(ACCESS_UNAVAILABLE_CODE, _REASONS[ACCESS_UNAVAILABLE_CODE])
        return self._refuse(ACCESS_UNAVAILABLE_CODE, 503)

    def _check_assertion(self, token: str) -> GuardDecision:
        if not token:
            return self._refuse(REFUSED_ACCESS_MISSING_CODE, 401)
        try:
            result = self._verifier(token)
        except Exception as exc:  # noqa: BLE001  # a verifier that dies must not open the door
            reason = f"the Access assertion verifier raised: {describe_exception(exc)}"
            self._degrade(REFUSED_ACCESS_VERIFIER_FAILED_CODE, reason)
            return self._refuse(REFUSED_ACCESS_VERIFIER_FAILED_CODE, 401)
        if not isinstance(result, AssertionResult):
            self._degrade(
                REFUSED_ACCESS_VERIFIER_FAILED_CODE,
                "the Access assertion verifier returned a non-AssertionResult value",
            )
            return self._refuse(REFUSED_ACCESS_VERIFIER_FAILED_CODE, 401)
        code = result.code or ACCESS_VERIFIER_MISSING_CODE
        if not result.valid and (
            getattr(result, "unavailable", False) is True or code == ACCESS_UNAVAILABLE_CODE
        ):
            return self._access_unavailable()
        # Any other answer means the keys were reachable: the next outage is a
        # new transition and is recorded again.
        self._access_down = False
        if result.valid:
            return _admitted_by_access(result)
        if code == ACCESS_VERIFIER_MISSING_CODE:
            self._degrade(code, _REASONS[ACCESS_VERIFIER_MISSING_CODE])
        return GuardDecision(
            allowed=False,
            guarded=True,
            status=403 if code in _ACCESS_FORBIDDEN_CODES else 401,
            code=code,
            reason=_REASONS.get(code) or _access_reason(code),
        )
