"""Shared fakes, helpers and fixtures for the `test_http_access` parts (moved verbatim)."""

from __future__ import annotations

import base64
import hashlib
import json
import random
from typing import Any

from embodiment.http import access as a

TEAM = "example-team.cloudflareaccess.com"


AUD = "synthetic-aud-tag-0123456789"


OPERATOR = "operator@example.com"


NOW = 1_800_000_000


_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


# ── synthetic test RSA keys: generated at test time, never committed ────────


def _is_prime(n: int, rng: random.Random) -> bool:
    if n < 4:
        return n in (2, 3)
    if n % 2 == 0:
        return False
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for _ in range(20):
        x = pow(rng.randrange(2, n - 1), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int, rng: random.Random) -> int:
    while True:
        cand = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if _is_prime(cand, rng) and (cand - 1) % 65537:
            return cand


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _int(value: int) -> str:
    return b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


class Keypair:
    """A 1024-bit RSA key from a fixed seed (insecure on purpose: test material only)."""

    def __init__(self, kid: str, seed: int) -> None:
        rng = random.Random(seed)  # nosec B311 - synthetic test key
        p, q = _prime(512, rng), _prime(512, rng)
        self.kid, self.n, self.e = kid, p * q, 65537
        self.d = pow(self.e, -1, (p - 1) * (q - 1))

    def jwk(self) -> dict[str, str]:
        return {
            "kid": self.kid,
            "kty": "RSA",
            "alg": "RS256",
            "use": "sig",
            "n": _int(self.n),
            "e": _int(self.e),
        }

    def sign(self, data: bytes) -> bytes:
        k = (self.n.bit_length() + 7) // 8
        t = _DIGEST_INFO + hashlib.sha256(data).digest()
        em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
        return pow(int.from_bytes(em, "big"), self.d, self.n).to_bytes(k, "big")


_KEYS: dict[str, Keypair] = {}


def keypair(kid: str = "kid-1", seed: int | None = None) -> Keypair:
    key = f"{kid}/{seed}"
    if key not in _KEYS:
        _KEYS[key] = Keypair(kid, seed if seed is not None else sum(map(ord, kid)))
    return _KEYS[key]


def jwks(*pairs: Keypair) -> dict[str, Any]:
    return {"keys": [p.jwk() for p in (pairs or (keypair(),))]}


def claims(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "aud": [AUD],
        "iss": f"https://{TEAM}",
        "sub": "user-sub-1",
        "email": OPERATOR,
        "iat": NOW - 10,
        "nbf": NOW - 10,
        "exp": NOW + 600,
    }
    base.update(changes)
    return {k: v for k, v in base.items() if v is not None}


def token(body: Any = None, *, pair: Keypair | None = None, header: Any = None) -> str:
    pair = pair or keypair()
    head = header if header is not None else {"alg": "RS256", "kid": pair.kid, "typ": "JWT"}
    payload = body if body is not None else claims()
    signing = f"{b64(json.dumps(head).encode())}.{b64(json.dumps(payload).encode())}"
    return f"{signing}.{b64(pair.sign(signing.encode()))}"


def verifier(
    fetches: list[int] | None = None,
    keyset: Any = None,
    emails: frozenset[str] = frozenset({OPERATOR}),
    **kw: Any,
) -> a.AccessVerifier:
    def fetch() -> Any:
        if fetches is not None:
            fetches.append(1)
        return keyset if keyset is not None else jwks()

    return a.AccessVerifier(TEAM, AUD, emails, fetch_jwks=fetch, clock=lambda: float(NOW), **kw)


def refused(v: a.AccessVerifier, tok: Any) -> a.AccessResult:
    result = v.verify(tok)
    assert isinstance(result, a.AccessResult)
    assert result.valid is False
    assert result.email == ""
    return result


def code(v: a.AccessVerifier, tok: Any) -> str:
    return refused(v, tok).code


# ── all-or-nothing configuration ─────────────────────────────────────────────

ENV = {
    "EMBODIMENT_ACCESS_TEAM_DOMAIN": TEAM,
    "EMBODIMENT_ACCESS_AUD": AUD,
    "EMBODIMENT_ACCESS_EMAILS": f"{OPERATOR}, second@example.com",
}
