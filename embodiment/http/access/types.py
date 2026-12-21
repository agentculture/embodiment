"""Cloudflare Access: the names, the refusal codes, the config, the result and the key helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from embodiment.http.guard import AssertionResult

ENV_TEAM_DOMAIN = "EMBODIMENT_ACCESS_TEAM_DOMAIN"


ENV_AUD = "EMBODIMENT_ACCESS_AUD"


ENV_EMAILS = "EMBODIMENT_ACCESS_EMAILS"


ACCESS_ENV = (ENV_TEAM_DOMAIN, ENV_AUD, ENV_EMAILS)


MALFORMED_CODE = "http-access-malformed"


UNKNOWN_KID_CODE = "http-access-unknown-kid"


BAD_SIGNATURE_CODE = "http-access-bad-signature"


BAD_ISSUER_CODE = "http-access-bad-issuer"


BAD_AUDIENCE_CODE = "http-access-bad-audience"


EXPIRED_CODE = "http-access-expired"


NOT_YET_VALID_CODE = "http-access-not-yet-valid"


#: A valid assertion for a service token. Gwen's public surface is for a person.
SERVICE_TOKEN_CODE = "http-access-service-token"  # nosec B105 - a code, not a secret


#: A valid assertion for a person who is not on the operator's allow-list.
EMAIL_NOT_ALLOWED_CODE = "http-access-email-not-allowed"


#: The JWKS could not be fetched (or held no usable key) and the token's ``kid``
#: is not cached. Infrastructure, not a bad token: ``unavailable=True``. Recorded.
UNAVAILABLE_CODE = "http-access-unavailable"


#: Access is partially configured, so every assertion is refused. Recorded.
CONFIG_INCOMPLETE_CODE = "http-access-config-incomplete"


#: Something inside the verifier failed unexpectedly. Fail closed. Recorded.
VERIFIER_ERROR_CODE = "http-access-verifier-error"


#: ``code -> reason``. Module literals only: a reason is safe to log because
#: nothing in it came from the request.
REASONS: dict[str, str] = {
    MALFORMED_CODE: "the Access assertion is not a well-formed RS256 JWT",
    UNKNOWN_KID_CODE: "the Access assertion names a signing key the team JWKS does not hold",
    BAD_SIGNATURE_CODE: "the Access assertion's signature does not verify",
    BAD_ISSUER_CODE: "the Access assertion was issued by another team",
    BAD_AUDIENCE_CODE: "the Access assertion is for another application",
    EXPIRED_CODE: "the Access assertion has expired",
    NOT_YET_VALID_CODE: "the Access assertion is not valid yet",
    SERVICE_TOKEN_CODE: "the Access assertion is for a service token, not a person",
    EMAIL_NOT_ALLOWED_CODE: "the Access assertion names a person not on the allow-list",
    UNAVAILABLE_CODE: "the Access signing keys could not be fetched, so nothing can be verified",
    CONFIG_INCOMPLETE_CODE: (
        "Cloudflare Access is partially configured, so every assertion is refused"
    ),
    VERIFIER_ERROR_CODE: "the Access verifier failed unexpectedly and refused",
}


#: Hard cap on the JWKS body read. pocketsync's figure, kept.
_JWKS_LIMIT = 1 << 20


#: Hard cap on a token. A Cloudflare assertion is ~1 KiB; a much longer string
#: is refused unparsed rather than base64-decoded.
_MAX_TOKEN_CHARS = 16384


#: The JWKS fetch's own timeout, and so how long a caller waits for another
#: caller's in-flight fetch — derived from the quantity it bounds.
_FETCH_TIMEOUT_S = 10.0


#: Schemes a pasted team-domain URL may carry; dropped, since the JWKS fetch is https-only.
_WEB_SCHEMES = frozenset({"https", "http"})


#: DER prefix of DigestInfo for SHA-256 (RFC 8017 section 9.2, note 1).
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


#: An allow-list is written comma- and/or whitespace-separated.
_EMAIL_SEPARATORS = re.compile(r"[,\s]+")


class AccessConfigError(ValueError):
    """The Access configuration is partial or malformed. ``missing`` names variables only."""

    def __init__(self, message: str, missing: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.missing = missing


class VerificationError(Exception):
    """Internal: a refused token. ``code`` is one of this module's codes, never token text."""

    def __init__(self, code: str) -> None:
        super().__init__(f"access token verification failed: {code}")
        self.code = code


@dataclass(frozen=True)
class AccessResult(AssertionResult):
    """The guard's :class:`AssertionResult`, plus what an Access verdict knows.

    ``unavailable`` is true only for :data:`UNAVAILABLE_CODE` — the guard's 503
    rather than its 401. ``email`` (lower-cased, empty unless ``valid``) and
    ``expires_at`` (the token's ``exp``, epoch seconds, ``None`` unless
    ``valid``) are for the host, e.g. to close a stream when its token lapses.
    ``email`` is kept out of ``repr`` so a logged result does not log a person.
    """

    unavailable: bool = False
    email: str = field(default="", repr=False)
    expires_at: Optional[float] = None


def _refusal(code: str) -> AccessResult:
    return AccessResult(
        valid=False,
        code=code,
        reason=REASONS[code],
        unavailable=code == UNAVAILABLE_CODE,
    )


def _parse_emails(raw: Any) -> frozenset[str]:
    if isinstance(raw, str):
        items: Iterable[Any] = _EMAIL_SEPARATORS.split(raw)
    else:
        items = raw or ()
    return frozenset(e.strip().lower() for e in items if isinstance(e, str) and e.strip())


@dataclass(frozen=True)
class AccessConfig:
    """The Access settings: the team domain and AUD tag pinned, and who may pass."""

    team_domain: str
    audience: str
    emails: frozenset[str]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Optional[AccessConfig]:
        """``None`` when all three are unset (off); :class:`AccessConfigError` when partial."""
        domain = (env.get(ENV_TEAM_DOMAIN) or "").strip()
        audience = (env.get(ENV_AUD) or "").strip()
        emails = _parse_emails(env.get(ENV_EMAILS) or "")
        present = {ENV_TEAM_DOMAIN: bool(domain), ENV_AUD: bool(audience), ENV_EMAILS: bool(emails)}
        if not any(present.values()):
            return None
        missing = tuple(name for name, set_ in present.items() if not set_)
        if missing:
            raise AccessConfigError(
                f"incomplete Access configuration: set {', '.join(ACCESS_ENV)} together, "
                f"or unset all of them (missing: {', '.join(missing)})",
                missing,
            )
        return cls(domain, audience, emails)


def _b64(segment: str) -> bytes:
    if not segment or not all(c.isalnum() or c in "-_" for c in segment):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _b64_int(segment: str) -> int:
    return int.from_bytes(_b64(segment), "big")


def verify_rs256(n: int, e: int, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 verification with SHA-256 (RFC 8017 8.2.2), standard library only."""
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    pad = k - len(t) - 3
    if pad < 8:
        return False
    expected = b"\x00\x01" + b"\xff" * pad + b"\x00" + t
    return hmac.compare_digest(em, expected)


def _parse_keys(document: Any) -> dict[str, tuple[int, int]]:
    keys: dict[str, tuple[int, int]] = {}
    entries = document.get("keys") if isinstance(document, Mapping) else None
    for jwk in entries if isinstance(entries, list) else []:
        if not isinstance(jwk, Mapping):
            continue
        kid = jwk.get("kid")
        if not kid or jwk.get("kty") != "RSA" or jwk.get("alg") != "RS256":
            continue
        if jwk.get("use") != "sig":
            continue
        try:
            n, e = _b64_int(str(jwk.get("n", ""))), _b64_int(str(jwk.get("e", "")))
        except ValueError:  # binascii.Error is a ValueError; this one key is skipped
            continue
        if n > 0 and e > 1:
            keys[str(kid)] = (n, e)
    return keys


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)
