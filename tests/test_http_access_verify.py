"""Part of the `test_http_access` tests (split by theme; helpers in `_http_access_support`)."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from embodiment.http import access as a
from embodiment.http import guard as g
from tests._http_access_support import (
    AUD,
    ENV,
    NOW,
    OPERATOR,
    TEAM,
    claims,
    jwks,
    refused,
    token,
    verifier,
)

# ── verify never raises ──────────────────────────────────────────────────────


def test_an_unexpected_fault_inside_verify_is_a_recorded_refusal(monkeypatch):
    recorded: list[str] = []
    v = verifier(on_degrade=lambda c, r: recorded.append(c))

    def explode(*args: Any) -> bool:
        raise ArithmeticError("boom")

    monkeypatch.setattr(a, "verify_rs256", explode)
    result = refused(v, token())
    assert result.code == a.VERIFIER_ERROR_CODE
    assert result.unavailable is False
    assert recorded == [a.VERIFIER_ERROR_CODE]


def test_a_clock_that_raises_is_a_refusal_not_an_exception():
    def clock() -> float:
        raise RuntimeError("no clock")

    v = a.AccessVerifier(TEAM, AUD, {OPERATOR}, fetch_jwks=jwks, clock=clock)
    assert refused(v, token()).code == a.VERIFIER_ERROR_CODE


def test_env_names_are_the_embodiment_pair_plus_emails():
    assert a.ACCESS_ENV == (
        "EMBODIMENT_ACCESS_TEAM_DOMAIN",
        "EMBODIMENT_ACCESS_AUD",
        "EMBODIMENT_ACCESS_EMAILS",
    )


def test_config_all_set():
    cfg = a.AccessConfig.from_env(ENV)
    assert cfg is not None
    assert (cfg.team_domain, cfg.audience) == (TEAM, AUD)
    assert cfg.emails == frozenset({OPERATOR, "second@example.com"})


def test_config_all_unset_is_off():
    assert a.AccessConfig.from_env({}) is None
    assert a.AccessConfig.from_env({k: " " for k in ENV}) is None


@pytest.mark.parametrize("missing", sorted(ENV))
def test_config_partial_is_refused(missing):
    env = {k: v for k, v in ENV.items() if k != missing}
    with pytest.raises(a.AccessConfigError) as ei:
        a.AccessConfig.from_env(env)
    assert "together" in str(ei.value)


def test_config_emails_of_only_separators_is_partial():
    with pytest.raises(a.AccessConfigError):
        a.AccessConfig.from_env({**ENV, "EMBODIMENT_ACCESS_EMAILS": " , ,"})


def test_verifier_requires_domain_and_audience():
    with pytest.raises(a.AccessConfigError):
        a.AccessVerifier("", AUD, {OPERATOR})
    with pytest.raises(a.AccessConfigError):
        a.AccessVerifier(TEAM, "", {OPERATOR})


def test_verifier_from_env_unset_is_none_so_the_guard_keeps_its_default():
    recorded: list[str] = []
    assert a.verifier_from_env({}, on_degrade=lambda c, r: recorded.append(c)) is None
    assert recorded == []


def test_verifier_from_env_complete_verifies():
    v = a.verifier_from_env(ENV, fetch_jwks=jwks, clock=lambda: float(NOW))
    assert isinstance(v, a.AccessVerifier)
    assert v.verify(token()).valid
    assert v.verify(token(claims(email="second@example.com"))).valid


@pytest.mark.parametrize("missing", sorted(ENV))
def test_verifier_from_env_partial_degrades_to_a_recorded_refusal(missing):
    recorded: list[tuple[str, str]] = []
    env = {k: v for k, v in ENV.items() if k != missing}
    v = a.verifier_from_env(env, on_degrade=lambda c, r: recorded.append((c, r)))
    assert v is not None
    result = v(token())
    assert isinstance(result, g.AssertionResult)
    assert (result.valid, result.code) == (False, a.CONFIG_INCOMPLETE_CODE)
    assert [c for c, _ in recorded] == [a.CONFIG_INCOMPLETE_CODE]
    assert missing in recorded[0][1]  # names the variable, never a value
    assert AUD not in recorded[0][1]
    assert TEAM not in recorded[0][1]


def test_access_module_is_stdlib_only():
    code_ = (
        "import sys\n"
        "for m in ('cryptography', 'jwt', 'httpx', 'culture_rules', 'pocketsync'):\n"
        "    sys.modules[m] = None\n"
        "import embodiment.http.access\n"
    )
    subprocess.run([sys.executable, "-c", code_], check=True)  # nosec B603


def test_module_header_cites_its_origins_and_owner():
    doc = a.__doc__ or ""
    for origin in (
        "pocketsync/web/access.py",
        "culture_rules/auth/access.py",
        "internal/auth/verifier.go",
    ):
        assert origin in doc
    assert "owned by embodiment" in doc
