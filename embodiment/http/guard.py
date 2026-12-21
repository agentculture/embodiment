"""embodiment.http.guard — who may reach the daemon over HTTP, and on what proof.

Task ``t16`` of the ``realtime-embodiment-app`` plan. This module is pure
policy: it takes the facts of one request — method, path, headers — and returns
a :class:`GuardDecision`. It opens no socket, reads no body, and never raises.
:mod:`embodiment.http.server` is the only caller.

Loopback is not authentication
------------------------------
``CLAUDE.md``'s constraint, restated because it is the whole reason this module
exists: a Cloudflare tunnel delivers a remote request from ``cloudflared``
running on 127.0.0.1. The peer address of a tunnelled request from the far side
of the internet is the same peer address as the operator's own browser. So the
guard never consults the peer address at all. What it checks instead:

1. **A duplicated or malformed guarded header** is refused outright. Two
   ``Host`` headers is request smuggling: one for whatever is in front, one for
   what is behind. A header carrying ``\\r``, ``\\n``, ``\\x00`` or any other
   control character never came from a well-behaved client.
2. **The ``Host``** must be on the allow-list — loopback names plus the
   operator's configured public hostname. This is the DNS-rebinding check: an
   attacker's page resolving ``attacker.example`` to 127.0.0.1 reaches the
   socket but arrives carrying its own name in ``Host``.
3. **The ``Origin``**, when present, must be on the allow-list. A browser sets
   it on every state-changing request and on a cross-origin ``EventSource``, so
   a foreign page cannot ride the operator's cookie.
4. **The install secret**, as ``Authorization: Bearer <secret>`` **or** the
   ``embodiment_secret`` cookie. Both exist because ``EventSource`` — the only
   way a browser consumes an SSE stream — cannot set a request header, so the
   stream must be able to authenticate by cookie. Compared with
   :func:`hmac.compare_digest`.
5. **A cookie credential must be vouched for by the browser itself** — by an
   allow-listed ``Origin``, or, when there is no ``Origin``, by
   ``Sec-Fetch-Site: same-origin``. Anything else is refused
   (:data:`REFUSED_COOKIE_WITHOUT_ORIGIN_CODE`). This is the CSRF rule, and
   round 2 corrected it against a real browser: the first version assumed a
   browser always names its origin on anything carrying a cookie, and Chrome
   sends **no** ``Origin`` on a same-origin ``EventSource`` GET — which is
   precisely the dashboard's own stream. It was refused 403 on every
   reconnect. What Chrome does send on every request is the fetch-metadata
   headers, which page script cannot forge, so the rule now reads the header
   the browser actually sets. ``same-site`` is refused alongside
   ``cross-site`` and ``none``: a sibling subdomain is not this origin. A
   client with neither header vouching for it — a pre-metadata browser, or a
   forged request — is refused and should present the bearer header instead,
   which keeps its own rule (a non-browser client needs no ``Origin``).
6. **A Cloudflare Access assertion**, required when — and only when — the
   request's ``Host`` is the configured public hostname.

On the public Host, Access REPLACES the install secret (task ``t7``)
--------------------------------------------------------------------
Operator decision q1. When an Access verifier is injected (``assertion_verifier``
— :func:`embodiment.http.access.verifier_from_env` builds it), a request whose
``Host`` is the public hostname is admitted by a valid ``Cf-Access-Jwt-Assertion``
**instead of** the install secret, which is then not consulted at all. Every
other Host — loopback, a LAN name — still needs the secret, whatever assertion
it carries: an assertion off the public Host did not come through Cloudflare.

The CSRF rule (5) extends to the assertion: Cloudflare injects it into *any*
request carrying the ``CF_Authorization`` cookie, a cross-site one included, so
it is as ambient as a cookie. An Access-admitted request must also carry an
allow-listed ``Origin`` or ``Sec-Fetch-Site: same-origin``
(:data:`REFUSED_ACCESS_WITHOUT_ORIGIN_CODE`, 403) — unless it is not admitted by
the JWT *alone*: the correct install secret as an ``Authorization: Bearer``
header vouches too, for the same reason it needs no ``Origin`` under rule 5 (a
cross-site page cannot set that header). The ``embodiment_secret`` cookie does
not vouch: it is as ambient as the assertion. The assertion is still required
either way. That check runs before the verifier, so a cross-site page cannot
make the daemon fetch the JWKS.

An Access JWKS that cannot be fetched is infrastructure, not a bad token: the
request is refused **503** with :data:`ACCESS_UNAVAILABLE_CODE`, recorded once
per outage (each transition into it, C3) and counted per request in
:attr:`Guard.access_unavailable`. An identity refusal (a service token, a person
off the allow-list) is 403; every other Access refusal is 401. An admitted
decision says how (:attr:`GuardDecision.admitted_by`), and for Access, who
(``identity``, kept out of ``repr`` and :meth:`GuardDecision.to_dict`) and until
when (``expires_at``) — the host closes a stream when that passes.

With no verifier injected (the Access env unset) none of this applies and the
guard is exactly the pre-``t7`` one: the secret first, then the refusing default.

What is guarded: every state-changing method, every ``/api/`` route, and
``/api/events``. Static assets are not: the dashboard has to load before it can
present a credential, and it ships no secrets (proved in
``tests/test_http_server.py``).

The Access assertion is an INJECTED seam, and its default REFUSES
---------------------------------------------------------------------
A real check validates the ``Cf-Access-Jwt-Assertion`` JWT's RS256 signature
against the team's JWKS at
``https://<team>.cloudflareaccess.com/cdn-cgi/access/certs``. **The standard
library cannot verify RS256** — ``hashlib``/``hmac`` give no RSA primitive —
and this package takes no new dependency for it (plan task ``t3`` pins the
approved set). So there is no verification here, and this module does not
pretend otherwise: :func:`refusing_assertion_verifier` is the default, it
always refuses, and it records :data:`ACCESS_VERIFIER_MISSING_CODE` so the
absence is a host-visible state rather than a quiet hole. The operator's chosen
verifier is injected through ``assertion_verifier``; a verifier that raises is
itself a recorded refusal (:data:`REFUSED_ACCESS_VERIFIER_FAILED_CODE`) —
fail closed, never fail open, and never on a JWKS fetch that timed out.

Nothing a refusal says can be read back
---------------------------------------
Wave-1 lesson 5. A :class:`GuardDecision`'s ``reason`` is a **fixed string per
code**, chosen from this module's own literals. It never contains the presented
secret, the assertion token, the offending ``Origin`` or ``Host``, or any other
attacker-controlled bytes: an attacker who can make the daemon log a string of
their choosing has a log-injection primitive, and an operator reading
``attacker.example`` back out of their own ledger learns nothing they could not
learn from the code alone. What the host needs is *which rule refused*, and
that is the code.
"""

from __future__ import annotations

from embodiment.http.guard_constants import (
    _ACCESS_FORBIDDEN_CODES,
    _MAX_ASSERTION_CHARS,
    _MAX_HEADER_CHARS,
    ACCESS_ASSERTION_HEADER,
    ACCESS_UNAVAILABLE_CODE,
    ACCESS_VERIFIER_MISSING_CODE,
    ADMITTED_BY_ACCESS,
    ADMITTED_BY_INLET,
    ADMITTED_BY_SECRET,
    AUTHORIZATION_SCHEME,
    DEFAULT_ALLOWED_HOSTS,
    GUARDED_PATH_PREFIXES,
    GUARDED_PATHS,
    INLET_CREDENTIAL_CREATED_CODE,
    INLET_CREDENTIAL_FILENAME,
    INLET_CREDENTIAL_SHARED_CODE,
    INLET_CREDENTIAL_TIGHTENED_CODE,
    INLET_CREDENTIAL_UNPERSISTED_CODE,
    INLET_CREDENTIAL_UNREADABLE_CODE,
    INLET_ROUTE,
    INSTALL_SECRET_FILENAME,
    LOCK_SUFFIX,
    MAX_SECRET_BYTES,
    MIN_SECRET_CHARS,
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
    REPAIR_WAIT_S,
    SAME_ORIGIN_SITE,
    SEC_FETCH_SITE_HEADER,
    SECRET_COOKIE_NAME,
    SECRET_CREATED_CODE,
    SECRET_ENTROPY_BYTES,
    SECRET_TIGHTENED_CODE,
    SECRET_UNPERSISTED_CODE,
    SECRET_UNREADABLE_CODE,
    SENSITIVE_HEADERS,
    STATE_CHANGING_METHODS,
)
from embodiment.http.guard_core import Guard
from embodiment.http.guard_secret_files import (
    load_or_create_inlet_credential,
    load_or_create_install_secret,
)
from embodiment.http.guard_types import (
    AssertionResult,
    AssertionVerifier,
    GuardConfig,
    GuardDecision,
    InstallSecret,
    refusing_assertion_verifier,
    requires_guard,
)

__all__ = [
    "SECRET_COOKIE_NAME",
    "AUTHORIZATION_SCHEME",
    "ACCESS_ASSERTION_HEADER",
    "SEC_FETCH_SITE_HEADER",
    "SAME_ORIGIN_SITE",
    "INSTALL_SECRET_FILENAME",
    "INLET_ROUTE",
    "INLET_CREDENTIAL_FILENAME",
    "REFUSED_INLET_CREDENTIAL_CODE",
    "REFUSED_INLET_HOST_CODE",
    "INLET_CREDENTIAL_SHARED_CODE",
    "INLET_CREDENTIAL_CREATED_CODE",
    "INLET_CREDENTIAL_TIGHTENED_CODE",
    "INLET_CREDENTIAL_UNPERSISTED_CODE",
    "INLET_CREDENTIAL_UNREADABLE_CODE",
    "ADMITTED_BY_INLET",
    "MAX_SECRET_BYTES",
    "MIN_SECRET_CHARS",
    "SECRET_ENTROPY_BYTES",
    "GUARDED_PATHS",
    "GUARDED_PATH_PREFIXES",
    "STATE_CHANGING_METHODS",
    "SENSITIVE_HEADERS",
    "DEFAULT_ALLOWED_HOSTS",
    "REFUSED_HOST_CODE",
    "REFUSED_ORIGIN_CODE",
    "REFUSED_SECRET_CODE",
    "REFUSED_COOKIE_WITHOUT_ORIGIN_CODE",
    "REFUSED_ACCESS_MISSING_CODE",
    "REFUSED_ACCESS_VERIFIER_FAILED_CODE",
    "REFUSED_ACCESS_WITHOUT_ORIGIN_CODE",
    "ACCESS_UNAVAILABLE_CODE",
    "ADMITTED_BY_SECRET",
    "ADMITTED_BY_ACCESS",
    "REFUSED_DUPLICATE_HEADER_CODE",
    "REFUSED_MALFORMED_HEADER_CODE",
    "ACCESS_VERIFIER_MISSING_CODE",
    "SECRET_CREATED_CODE",
    "SECRET_TIGHTENED_CODE",
    "SECRET_UNPERSISTED_CODE",
    "SECRET_UNREADABLE_CODE",
    "AssertionResult",
    "AssertionVerifier",
    "GuardConfig",
    "GuardDecision",
    "Guard",
    "InstallSecret",
    "requires_guard",
    "refusing_assertion_verifier",
    "load_or_create_install_secret",
    "load_or_create_inlet_credential",
    "LOCK_SUFFIX",
    "_ACCESS_FORBIDDEN_CODES",
    "_MAX_ASSERTION_CHARS",
    "_MAX_HEADER_CHARS",
    "REPAIR_WAIT_S",
]
