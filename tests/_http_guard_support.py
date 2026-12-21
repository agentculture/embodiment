"""Shared fakes, helpers and fixtures for the `test_http_guard` parts (moved verbatim)."""

from __future__ import annotations

from embodiment.http import access as a
from embodiment.http import guard as g
from tests._http_access_support import AUD, NOW, OPERATOR, TEAM, jwks, token

MARKER_SECRET = "s3cr3t-MARKER-INSTALL-2f9a"  # nosec B105 - a test literal


MARKER_TOKEN = "MARKER-ACCESS-ASSERTION-7b31"  # nosec B105 - a test literal


def make_guard(**kwargs: object) -> g.Guard:
    """A guard on the defaults this task ships, with *kwargs* overriding."""
    config_kwargs: dict[str, object] = {
        "install_secret": MARKER_SECRET,
        "allowed_origins": frozenset({"http://127.0.0.1:8823"}),
    }
    verifier = kwargs.pop("assertion_verifier", None)
    on_degrade = kwargs.pop("on_degrade", None)
    config_kwargs.update(kwargs)
    config = g.GuardConfig(**config_kwargs)  # type: ignore[arg-type]
    return g.Guard(config, assertion_verifier=verifier, on_degrade=on_degrade)


def headers(**overrides: str | None) -> dict[str, str]:
    """The header set a same-origin browser POST would carry."""
    base = {
        "Host": "127.0.0.1:8823",
        "Origin": "http://127.0.0.1:8823",
        "Authorization": f"Bearer {MARKER_SECRET}",
    }
    for key, value in overrides.items():
        name = key.replace("_", "-")
        if value is None:
            base.pop(name, None)
        else:
            base[name] = value
    return base


# ── t7: on the public Host an Access JWT replaces the install secret ─────────
#
# Operator decision q1 (spec c26/h26): a valid Access assertion admits a
# public-Host request WITHOUT the install secret; loopback and LAN still need
# the secret; with the Access env unset nothing changes. The CSRF rule extends
# to the assertion (c47/h39): Cloudflare injects it into any request carrying
# the ``CF_Authorization`` cookie, cross-site ones included. An unreachable
# JWKS is a 503 with its own code (c20/h8). Every key and identity below is
# synthetic and generated at test time; nothing comes from Gwen's real store.

PUBLIC = "gwen.example.org"


LAN = "192.168.7.20"


def access_verifier(
    *, fetch: object = None, emails: frozenset[str] = frozenset({OPERATOR}), **kw: object
) -> a.AccessVerifier:
    """The REAL verifier, on a fake JWKS and a frozen clock."""

    def default_fetch() -> object:
        return jwks()

    return a.AccessVerifier(
        TEAM,
        AUD,
        emails,
        fetch_jwks=fetch or default_fetch,  # type: ignore[arg-type]
        clock=lambda: float(NOW),
        **kw,  # type: ignore[arg-type]
    )


def access_guard(verifier: object = None, **kwargs: object) -> g.Guard:
    """A guard with Access configured, the public Origin allow-listed, a LAN host."""
    kwargs.setdefault("public_hostname", PUBLIC)
    kwargs.setdefault("allowed_origins", frozenset({"http://127.0.0.1:8823", f"https://{PUBLIC}"}))
    kwargs.setdefault("allowed_hosts", g.DEFAULT_ALLOWED_HOSTS | {LAN})
    return make_guard(
        assertion_verifier=verifier if verifier is not None else access_verifier(), **kwargs
    )


def public(**overrides: str | None) -> dict[str, str]:
    """What the dashboard's same-origin EventSource sends through Cloudflare:
    no Origin, no install secret, the edge's assertion, the browser's metadata."""
    base: dict[str, str | None] = {
        "Host": PUBLIC,
        "Origin": None,
        "Authorization": None,
        "Cf-Access-Jwt-Assertion": token(),
        "Sec-Fetch-Site": "same-origin",
    }
    base.update(overrides)
    return headers(**base)
