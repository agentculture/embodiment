"""The guard's names, headers, limits and refusal codes."""

from __future__ import annotations

#: The cookie the dashboard's ``EventSource`` authenticates with. A header is
#: preferred everywhere a header is possible; this exists because
#: ``EventSource`` cannot set one.
SECRET_COOKIE_NAME = "embodiment_secret"  # nosec B105 - a cookie NAME, not a secret


#: The ``Authorization`` scheme, matched case-insensitively per RFC 7235.
AUTHORIZATION_SCHEME = "bearer"  # nosec B105 - a scheme name, not a secret


#: The header Cloudflare Access puts its signed JWT in.
ACCESS_ASSERTION_HEADER = "cf-access-jwt-assertion"


#: The fetch-metadata header a browser sets on every request and page script
#: cannot touch. It is what lets a same-origin ``EventSource`` — which sends no
#: ``Origin`` — prove it is same-origin. See the module docstring, rule 5.
SEC_FETCH_SITE_HEADER = "sec-fetch-site"


#: The ONLY ``Sec-Fetch-Site`` value that vouches for a cookie credential,
#: matched exactly (surrounding whitespace aside). ``same-site`` does not: a
#: sibling subdomain is not this origin.
SAME_ORIGIN_SITE = "same-origin"


#: The install secret's filename inside the daemon's state directory.
INSTALL_SECRET_FILENAME = "install-secret"  # nosec B105 - a filename, not a secret


#: The one route a relayed event enters by (task ``t14`` of the D5 plan). Its
#: credential is the inlet's own: the install secret does not open it, and the
#: inlet's credential opens nothing else. The guard and the server both read
#: this constant, so the two cannot disagree about which path is the inlet.
INLET_ROUTE = "/api/inlet/event"


#: The inlet credential's filename inside the daemon's state directory: a file
#: of its own, mode 0600, never the install secret's file.
INLET_CREDENTIAL_FILENAME = "inlet-credential"


#: Hard cap on how much of the secret file is read. A **judgement call**: the
#: secret this module generates is ~43 characters, so 4 KiB is generous
#: headroom for an operator-supplied one while bounding what a planted
#: multi-gigabyte file at that path can cost.
MAX_SECRET_BYTES = 4096


#: Below this, a secret read off disk is treated as no secret at all.
MIN_SECRET_CHARS = 16


#: Suffix of the lock one daemon takes to repair an unusable secret file, so
#: that concurrent starts converge instead of each replacing the other's work.
#: See :func:`_repair_unusable`.
LOCK_SUFFIX = ".lock"


#: How long a daemon waits for whoever holds that lock. A **judgement call**
#: bounded by what it waits FOR: writing ~43 bytes and renaming them, which is
#: microseconds, so two seconds is four orders of magnitude of slack and still
#: a deadline rather than a hang.
REPAIR_WAIT_S = 2.0


#: Poll interval while waiting. Short because the thing waited on is short.
REPAIR_POLL_S = 0.005


#: How many times the create path re-tries the whole read/publish/repair cycle
#: before giving up on persistence. Two: one ordinary attempt, one after
#: stealing a lock whose holder died.
CREATE_ATTEMPTS = 2


#: Bytes of entropy in a generated secret — 32 bytes, ~43 url-safe characters.
SECRET_ENTROPY_BYTES = 32


#: Exact paths that are guarded whatever the method, on top of everything
#: under :data:`GUARDED_PATH_PREFIXES`. The live stream is ``/api/events`` and
#: is already covered by the ``/api/`` prefix; bare ``/events`` is listed
#: because it was this task's original route, and a stale client asking for it
#: must be refused by the guard rather than falling through to static serving.
GUARDED_PATHS = frozenset({"/events", "/api/events"})


#: Path prefixes that are guarded whatever the method.
GUARDED_PATH_PREFIXES = ("/api/",)


#: Methods that change state, and are therefore guarded on every path.
STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


#: Headers whose duplication or malformation is refused outright: each one is
#: an input to a decision below, so two of them is two decisions.
SENSITIVE_HEADERS = (
    "host",
    "origin",
    "authorization",
    "cookie",
    ACCESS_ASSERTION_HEADER,
    SEC_FETCH_SITE_HEADER,
)


#: The hosts a loopback-bound daemon answers to. The operator's public hostname
#: is added by :class:`Guard` when one is configured.
DEFAULT_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", "0:0:0:0:0:0:0:1"})


#: The ``Host`` is not on the allow-list — the DNS-rebinding refusal.
REFUSED_HOST_CODE = "http-refused-host"


#: An ``Origin`` header was present and is not on the allow-list.
REFUSED_ORIGIN_CODE = "http-refused-origin"


#: No install secret was presented, or the one presented did not match.
REFUSED_SECRET_CODE = "http-refused-secret"  # nosec B105 - a code, not a secret


#: A cookie credential arrived with neither an allow-listed ``Origin`` nor
#: ``Sec-Fetch-Site: same-origin`` — the CSRF refusal. The code keeps its
#: original name after the round-2 widening: it is what a host greps for, and
#: renaming it would break every ledger entry already written.
REFUSED_COOKIE_WITHOUT_ORIGIN_CODE = "http-refused-cookie-without-origin"


#: The ``Host`` is the public hostname and no Access assertion was presented.
REFUSED_ACCESS_MISSING_CODE = "http-refused-access-missing"


#: The injected verifier raised, or returned something that is not an
#: :class:`AssertionResult`. Fail closed.
REFUSED_ACCESS_VERIFIER_FAILED_CODE = "http-refused-access-verifier-failed"


#: An Access assertion arrived on the public Host with neither an allow-listed
#: ``Origin`` nor ``Sec-Fetch-Site: same-origin`` — the CSRF refusal for the
#: assertion path. Cloudflare injects the assertion into any request carrying
#: its cookie, cross-site ones included.
REFUSED_ACCESS_WITHOUT_ORIGIN_CODE = "http-refused-access-without-origin"


#: The Access signing keys could not be fetched, so nothing can be verified:
#: 503, not 401. The SAME literal as :data:`embodiment.http.access.UNAVAILABLE_CODE`
#: (pinned by a test) — ``access`` imports this module, so this module cannot
#: import it back at module scope.
ACCESS_UNAVAILABLE_CODE = "http-access-unavailable"


#: A sensitive header appeared twice with different values (smuggling).
REFUSED_DUPLICATE_HEADER_CODE = "http-refused-duplicate-header"


#: A guarded header carried a control or format character.
REFUSED_MALFORMED_HEADER_CODE = "http-refused-malformed-header"


#: No Access verifier is configured, so a public-hostname request cannot be
#: validated and is refused. The honest name for "this half is not built".
ACCESS_VERIFIER_MISSING_CODE = "http-access-verifier-missing"


#: The inlet was reached without its credential, or with a wrong one - and the
#: install secret is a wrong one there.
REFUSED_INLET_CREDENTIAL_CODE = "http-refused-inlet-credential"  # nosec B105 - a code


#: The inlet was reached by the public hostname. A relay runs on this machine
#: and reaches the loopback; nothing arriving through the tunnel is a relay.
REFUSED_INLET_HOST_CODE = "http-refused-inlet-host"


#: The inlet's credential and the install secret are the same string, so the
#: inlet is closed rather than opened to whoever holds the install secret.
INLET_CREDENTIAL_SHARED_CODE = "http-inlet-credential-shared"  # nosec B105 - a code


#: The inlet credential's file lifecycle codes, the install secret's four.
INLET_CREDENTIAL_CREATED_CODE = "http-inlet-credential-created"  # nosec B105


INLET_CREDENTIAL_TIGHTENED_CODE = "http-inlet-credential-tightened"  # nosec B105


INLET_CREDENTIAL_UNPERSISTED_CODE = "http-inlet-credential-unpersisted"  # nosec B105


INLET_CREDENTIAL_UNREADABLE_CODE = "http-inlet-credential-unreadable"  # nosec B105


#: A fresh install secret was generated and written.
SECRET_CREATED_CODE = "http-install-secret-created"  # nosec B105


#: An existing secret file was more open than 0600 and was tightened.
SECRET_TIGHTENED_CODE = "http-install-secret-tightened"  # nosec B105


#: The secret could not be written; the daemon is running on an in-memory one
#: that dies with the process (every client must re-read it after a restart).
SECRET_UNPERSISTED_CODE = "http-install-secret-unpersisted"  # nosec B105


#: A secret file exists but could not be read (a symlink, wrong owner, an
#: OSError). Never followed, never overwritten — refused into an in-memory one.
SECRET_UNREADABLE_CODE = "http-install-secret-unreadable"  # nosec B105


#: The fixed reason text for each refusal. Fixed, because a reason built from
#: request data is a log-injection primitive (see the module docstring).
_REASONS: dict[str, str] = {
    REFUSED_HOST_CODE: "the Host header is not on the allow-list",
    REFUSED_ORIGIN_CODE: "the Origin header is not on the allow-list",
    REFUSED_SECRET_CODE: "no valid install secret was presented",
    REFUSED_COOKIE_WITHOUT_ORIGIN_CODE: (
        "a cookie credential arrived with neither an allow-listed Origin nor "
        "Sec-Fetch-Site: same-origin; use the Authorization header for a "
        "non-browser client"
    ),
    REFUSED_ACCESS_MISSING_CODE: ("the public hostname requires a Cf-Access-Jwt-Assertion header"),
    REFUSED_ACCESS_VERIFIER_FAILED_CODE: "the Access assertion verifier failed",
    REFUSED_ACCESS_WITHOUT_ORIGIN_CODE: (
        "an Access assertion arrived with neither an allow-listed Origin nor "
        "Sec-Fetch-Site: same-origin"
    ),
    ACCESS_UNAVAILABLE_CODE: (
        "the Access signing keys could not be fetched, so nothing can be verified"
    ),
    REFUSED_INLET_CREDENTIAL_CODE: "no valid inlet credential was presented",
    REFUSED_INLET_HOST_CODE: "the event inlet is not served on the public hostname",
    INLET_CREDENTIAL_SHARED_CODE: "the inlet credential equals the install secret",
    REFUSED_DUPLICATE_HEADER_CODE: "a guarded header was sent more than once",
    REFUSED_MALFORMED_HEADER_CODE: "a guarded header carried a control character",
    ACCESS_VERIFIER_MISSING_CODE: (
        "no Cloudflare Access assertion verifier is configured, so a request "
        "on the public hostname cannot be validated and is refused"
    ),
}


#: Unicode categories no guarded header value may contain. The same set
#: :mod:`embodiment.safe_reason` strips, used here to REFUSE rather than to
#: clean: a ``Host`` with a bidi override in it is not a host.
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


#: Hard cap on a guarded header value. Longer is refused unread. A
#: **judgement call**: a Host, an Origin, a bearer token and a JWT assertion
#: are all well under this, and the one header that legitimately gets long is
#: ``Cookie``, which has its own larger cap below.
_MAX_HEADER_CHARS = 2048


#: ``Cookie`` alone: a browser's jar for one origin can genuinely run to a few
#: KiB, and refusing it as malformed would refuse the operator rather than an
#: attacker. Still bounded, and still control-character-free.
_MAX_COOKIE_CHARS = 16384


#: ``Cf-Access-Jwt-Assertion`` alone, and **deliberately the verifier's own token
#: cap** (:data:`embodiment.http.access._MAX_TOKEN_CHARS`, pinned equal by a
#: test). A Cloudflare assertion is ~1 KiB, but it carries the identity's
#: claims and an IdP with many groups pushes it past the 2 KiB above — refusing
#: that as "malformed" would refuse the operator, not an attacker. Matching the
#: verifier means the guard never refuses a token the verifier would accept,
#: and anything longer is refused here, unread, before any base64 decode.
_MAX_ASSERTION_CHARS = 16384


#: Per-header caps; every other guarded header gets :data:`_MAX_HEADER_CHARS`.
_HEADER_CAPS = {"cookie": _MAX_COOKIE_CHARS, ACCESS_ASSERTION_HEADER: _MAX_ASSERTION_CHARS}


#: Access refusals that are about WHO, not whether the token is genuine: a
#: service token, a person off the allow-list. 403 rather than 401. The same
#: literals as :mod:`embodiment.http.access` (pinned by a test).
_ACCESS_FORBIDDEN_CODES = frozenset({"http-access-service-token", "http-access-email-not-allowed"})


#: :attr:`GuardDecision.admitted_by` for a request the install secret admitted.
ADMITTED_BY_SECRET = "install-secret"  # nosec B105 - a label, not a secret


#: :attr:`GuardDecision.admitted_by` for a request an Access assertion admitted.
ADMITTED_BY_ACCESS = "access"


#: :attr:`GuardDecision.admitted_by` for a request the inlet credential admitted.
ADMITTED_BY_INLET = "inlet-credential"  # nosec B105 - a label, not a secret
