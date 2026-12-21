"""The Cloudflare Access verifier: synthetic RSA keys, a fake JWKS, no network.

Task ``t3`` of the ``gwen-remembers-recordings`` plan. Modelled on pocketsync's
``tests/test_web_access.py`` (cite-don't-import, like the module under test),
with what embodiment adds on top: the operator's email allow-list, the refusal
of service tokens, a result the guard's ``AssertionVerifier`` seam takes, a
``verify`` that never raises, and a JWKS fault that is recorded (C3).

Every key here is generated at test time from a fixed seed by a small
pure-Python keygen — the dev environment carries no ``cryptography``, and this
package takes no dependency for a test. Every identity is synthetic: the repo
is public, and nothing here comes from Gwen's real store.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from embodiment.http import access as a
from embodiment.http import guard as g
from tests._http_access_support import (
    AUD,
    NOW,
    OPERATOR,
    TEAM,
    b64,
    claims,
    code,
    jwks,
    keypair,
    refused,
    token,
    verifier,
)

# ── the result fits the guard's seam ─────────────────────────────────────────


def test_valid_operator_token_is_admitted_with_its_email_and_expiry():
    result = verifier().verify(token())
    assert isinstance(result, g.AssertionResult)  # the guard's isinstance check passes
    assert result.valid is True
    assert result.code == ""
    assert result.unavailable is False
    assert result.email == OPERATOR
    assert result.expires_at == float(NOW + 600)


def test_the_verifier_is_an_assertion_verifier_the_guard_admits():
    guard = g.Guard(
        g.GuardConfig(install_secret="s" * 32, public_hostname="gwen.example.com"),
        assertion_verifier=verifier(),
    )
    base = {"Host": "gwen.example.com", "Authorization": "Bearer " + "s" * 32}
    ok = guard.check("GET", "/api/status", {**base, "Cf-Access-Jwt-Assertion": token()})
    assert ok.allowed
    forged = token(pair=keypair("kid-1", seed=999))
    bad = guard.check("GET", "/api/status", {**base, "Cf-Access-Jwt-Assertion": forged})
    assert not bad.allowed
    assert bad.code == a.BAD_SIGNATURE_CODE


def test_audience_may_be_a_single_string():
    assert verifier().verify(token(claims(aud=AUD))).valid


# ── each failure has its own safe reason ─────────────────────────────────────


def test_forged_signature_is_refused():
    forger = keypair("kid-1", seed=999)  # same kid, different key
    assert forger.n != keypair().n
    assert code(verifier(), token(pair=forger)) == a.BAD_SIGNATURE_CODE


def test_tampered_payload_is_refused():
    head, _, sig = token().split(".")
    evil = b64(json.dumps(claims(email="intruder@example.com")).encode())
    assert code(verifier(), f"{head}.{evil}.{sig}") == a.BAD_SIGNATURE_CODE


def test_expired_token_is_refused():
    assert code(verifier(), token(claims(exp=NOW - 1))) == a.EXPIRED_CODE
    assert code(verifier(), token(claims(exp=NOW))) == a.EXPIRED_CODE


def test_not_yet_valid_token_is_refused():
    assert code(verifier(), token(claims(nbf=NOW + 60))) == a.NOT_YET_VALID_CODE


def test_wrong_audience_is_refused():
    assert code(verifier(), token(claims(aud=["someone-else"]))) == a.BAD_AUDIENCE_CODE


def test_wrong_issuer_is_refused():
    assert code(verifier(), token(claims(iss="https://evil.example.com"))) == a.BAD_ISSUER_CODE


def test_unknown_kid_is_refused():
    assert code(verifier(), token(pair=keypair("kid-2"))) == a.UNKNOWN_KID_CODE


@pytest.mark.parametrize(
    "header",
    [{"alg": "none", "kid": "kid-1"}, {"alg": "HS256", "kid": "kid-1"}, {"alg": "RS256"}],
)
def test_algorithm_confusion_and_missing_kid_are_malformed(header):
    assert code(verifier(), token(header=header)) == a.MALFORMED_CODE


@pytest.mark.parametrize("bad", ["", "a.b", "a.b.c.d", "!!.!!.!!", "x.y.z", None, 42, b"a.b.c"])
def test_malformed_tokens_are_refused(bad):
    assert code(verifier(), bad) == a.MALFORMED_CODE


def test_missing_exp_is_malformed():
    assert code(verifier(), token(claims(exp=None))) == a.MALFORMED_CODE


def test_every_refusal_code_is_distinct_and_has_a_fixed_reason():
    codes = [
        a.MALFORMED_CODE,
        a.UNKNOWN_KID_CODE,
        a.BAD_SIGNATURE_CODE,
        a.BAD_ISSUER_CODE,
        a.BAD_AUDIENCE_CODE,
        a.EXPIRED_CODE,
        a.NOT_YET_VALID_CODE,
        a.SERVICE_TOKEN_CODE,
        a.EMAIL_NOT_ALLOWED_CODE,
        a.UNAVAILABLE_CODE,
        a.CONFIG_INCOMPLETE_CODE,
        a.VERIFIER_ERROR_CODE,
    ]
    assert len(set(codes)) == len(codes)
    assert all(c.startswith("http-access-") for c in codes)
    assert set(a.REASONS) == set(codes)
    assert len(set(a.REASONS.values())) == len(codes)


def test_reason_never_carries_token_material_or_the_email():
    tok = token(claims(email="intruder@example.com"))
    result = refused(verifier(), tok)
    for part in tok.split("."):
        assert part not in result.reason
    assert "intruder" not in result.reason
    assert "intruder" not in repr(result)
    assert result.reason == a.REASONS[result.code]


# ── the allow-list: only the operator's sso identity is admitted ─────────────


def test_another_email_is_refused_even_with_a_valid_signature():
    assert code(verifier(), token(claims(email="intruder@example.com"))) == (
        a.EMAIL_NOT_ALLOWED_CODE
    )


def test_service_token_is_refused_even_with_a_valid_signature():
    service = claims(email=None, common_name="ci.abc.access", sub="")
    assert code(verifier(), token(service)) == a.SERVICE_TOKEN_CODE


def test_service_token_naming_an_allowed_email_is_still_refused():
    # A common_name marks a service token; an email beside it does not make it a person.
    both = claims(common_name="ci.abc.access")
    assert code(verifier(), token(both)) == a.SERVICE_TOKEN_CODE


def test_allow_list_matches_email_case_insensitively():
    v = verifier(emails=frozenset({"Operator@Example.COM"}))
    assert v.verify(token(claims(email="OPERATOR@example.com"))).valid


def test_sso_identity_needs_a_subject():
    assert code(verifier(), token(claims(sub=None))) == a.MALFORMED_CODE


def test_an_empty_allow_list_is_refused_at_construction():
    empty, blank = frozenset(), frozenset({" ", ""})
    with pytest.raises(a.AccessConfigError):
        verifier(emails=empty)
    with pytest.raises(a.AccessConfigError):
        verifier(emails=blank)


# ── JWKS cache: refetch window, rotation, unreachable ────────────────────────


def test_unknown_kid_refetches_once_per_window_then_refuses():
    fetches: list[int] = []
    v = verifier(fetches)
    assert v.verify(token()).valid
    assert len(fetches) == 1
    other = keypair("kid-2")
    assert code(v, token(pair=other)) == a.UNKNOWN_KID_CODE
    assert code(v, token(pair=other)) == a.UNKNOWN_KID_CODE
    assert len(fetches) == 2  # one forced refetch inside the window, not one per request


def test_unknown_kid_refetches_again_after_window():
    now = {"t": float(NOW)}
    fetches: list[int] = []

    def fetch() -> Any:
        fetches.append(1)
        return jwks()

    v = a.AccessVerifier(
        TEAM, AUD, {OPERATOR}, fetch_jwks=fetch, clock=lambda: now["t"], refetch_window=60
    )
    assert v.verify(token()).valid
    other = keypair("kid-2")
    assert code(v, token(pair=other)) == a.UNKNOWN_KID_CODE
    now["t"] += 61
    assert code(v, token(pair=other)) == a.UNKNOWN_KID_CODE
    assert len(fetches) == 3


def test_key_rotation_is_picked_up_on_kid_miss():
    box = {"value": jwks()}
    v = a.AccessVerifier(
        TEAM, AUD, {OPERATOR}, fetch_jwks=lambda: box["value"], clock=lambda: float(NOW)
    )
    assert v.verify(token()).valid
    box["value"] = jwks(keypair("kid-2"))
    assert v.verify(token(pair=keypair("kid-2"))).valid


def test_jwks_unreachable_is_unavailable_distinct_from_a_refusal_and_negative_cached():
    calls: list[int] = []
    recorded: list[tuple[str, str]] = []

    def boom() -> Any:
        calls.append(1)
        raise OSError("network down MARKER-SECRET-HOSTNAME")

    v = a.AccessVerifier(
        TEAM,
        AUD,
        {OPERATOR},
        fetch_jwks=boom,
        clock=lambda: float(NOW),
        on_degrade=lambda c, r: recorded.append((c, r)),
    )
    first = refused(v, token())
    assert (first.code, first.unavailable) == (a.UNAVAILABLE_CODE, True)
    assert refused(v, token()).unavailable is True
    assert len(calls) == 1  # negative cache: no fetch per request
    # Recorded once, per failed fetch, and the exception's message never rides along.
    assert [c for c, _ in recorded] == [a.UNAVAILABLE_CODE]
    assert "MARKER" not in recorded[0][1]
    assert "OSError" in recorded[0][1]
    assert v.jwks_failures == 1
    # An ordinary refusal is NOT unavailable: the guard can tell 503 from 401.
    assert refused(verifier(), token(claims(exp=NOW - 1))).unavailable is False


def test_jwks_with_no_usable_key_is_recorded_as_unavailable():
    recorded: list[str] = []
    v = verifier(keyset={"keys": []}, on_degrade=lambda c, r: recorded.append(c))
    assert refused(v, token()).unavailable is True
    assert recorded == [a.UNAVAILABLE_CODE]


def test_jwks_recovers_after_window():
    now = {"t": float(NOW)}
    up = {"ok": False}

    def fetch() -> Any:
        if not up["ok"]:
            raise OSError("down")
        return jwks()

    v = a.AccessVerifier(
        TEAM, AUD, {OPERATOR}, fetch_jwks=fetch, clock=lambda: now["t"], refetch_window=60
    )
    assert code(v, token()) == a.UNAVAILABLE_CODE
    up["ok"] = True
    now["t"] += 61
    assert v.verify(token()).valid


def test_a_broken_degradation_sink_is_counted_not_raised():
    def sink(c: str, r: str) -> None:
        raise RuntimeError("sink down")

    v = verifier(keyset={"keys": []}, on_degrade=sink)
    assert refused(v, token()).code == a.UNAVAILABLE_CODE
    assert v.hook_errors == 1


def test_jwks_entries_that_are_not_rs256_signing_keys_are_ignored():
    jwk = keypair().jwk()
    keyset = {"keys": [{**jwk, "use": "enc"}, {**jwk, "kty": "EC"}, {**jwk, "alg": "RS512"}]}
    assert code(verifier(keyset=keyset), token()) in (a.UNKNOWN_KID_CODE, a.UNAVAILABLE_CODE)


def test_team_domain_scheme_is_dropped_and_jwks_is_https():
    v = a.AccessVerifier(f"HTTP://{TEAM}/", AUD, {OPERATOR}, fetch_jwks=jwks)
    assert v.team_domain == TEAM
    assert v.jwks_url == f"https://{TEAM}/cdn-cgi/access/certs"


def test_verify_rs256_roundtrip():
    pair = keypair()
    sig = pair.sign(b"hello")
    assert a.verify_rs256(pair.n, pair.e, b"hello", sig)
    assert not a.verify_rs256(pair.n, pair.e, b"hellO", sig)
    assert not a.verify_rs256(pair.n, pair.e, b"hello", sig[:-1])
    assert not a.verify_rs256(pair.n, pair.e, b"hello", b"\x00" * len(sig))
