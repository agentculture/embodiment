"""Part of the `test_http_guard` tests (split by theme; helpers in `_http_guard_support`)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from embodiment.http import access as a
from embodiment.http import guard as g
from tests._http_access_support import NOW, OPERATOR, TEAM, claims, keypair, token
from tests._http_guard_support import (
    LAN,
    MARKER_SECRET,
    PUBLIC,
    access_guard,
    access_verifier,
    headers,
    public,
)


class TestAValidAssertionReplacesTheSecret:
    """Criterion 3."""

    def test_a_valid_assertion_admits_the_stream_without_the_secret(self) -> None:
        decision = access_guard().check("GET", "/api/events", public())
        assert decision.allowed is True, decision.code
        assert decision.admitted_by == g.ADMITTED_BY_ACCESS
        assert decision.identity == OPERATOR
        assert decision.expires_at == float(NOW + 600)

    def test_a_valid_assertion_admits_a_post_with_the_public_origin(self) -> None:
        decision = access_guard().check(
            "POST",
            "/api/mic/mute",
            public(Origin=f"https://{PUBLIC}", **{"Sec-Fetch-Site": None}),
        )
        assert decision.allowed is True, decision.code
        assert decision.admitted_by == g.ADMITTED_BY_ACCESS

    def test_the_secret_is_not_consulted_on_the_public_host(self) -> None:
        """Neither a wrong bearer nor the right one changes an Access verdict."""
        guard = access_guard()
        wrong = guard.check("GET", "/api/events", public(Authorization="Bearer not-it"))
        assert wrong.allowed is True
        assert wrong.admitted_by == g.ADMITTED_BY_ACCESS
        right_without_token = guard.check(
            "GET",
            "/api/events",
            public(Authorization=f"Bearer {MARKER_SECRET}", **{"Cf-Access-Jwt-Assertion": None}),
        )
        assert right_without_token.allowed is False
        assert right_without_token.code == g.REFUSED_ACCESS_MISSING_CODE

    def test_loopback_still_requires_the_secret_whatever_the_assertion(self) -> None:
        guard = access_guard()
        refused = guard.check("GET", "/api/events", public(Host="127.0.0.1:8823"))
        assert refused.allowed is False
        assert refused.code == g.REFUSED_SECRET_CODE
        allowed = guard.check("POST", "/api/voice/start", headers())
        assert allowed.allowed is True
        assert allowed.admitted_by == g.ADMITTED_BY_SECRET
        assert allowed.identity == ""
        assert allowed.expires_at is None

    def test_a_lan_host_still_requires_the_secret_whatever_the_assertion(self) -> None:
        guard = access_guard()
        refused = guard.check("GET", "/api/events", public(Host=f"{LAN}:8823"))
        assert refused.allowed is False
        assert refused.code == g.REFUSED_SECRET_CODE
        allowed = guard.check(
            "GET",
            "/api/events",
            public(Host=f"{LAN}:8823", Authorization=f"Bearer {MARKER_SECRET}"),
        )
        assert allowed.allowed is True
        assert allowed.admitted_by == g.ADMITTED_BY_SECRET

    def test_an_unguarded_request_names_no_admission(self) -> None:
        decision = access_guard().check("GET", "/index.html", {"Host": PUBLIC})
        assert decision.allowed is True
        assert decision.guarded is False
        assert decision.admitted_by == ""

    def test_a_plain_assertion_result_admits_without_identity_or_expiry(self) -> None:
        guard = access_guard(lambda tok: g.AssertionResult(valid=True))
        decision = guard.check("GET", "/api/events", public())
        assert decision.allowed is True
        assert decision.admitted_by == g.ADMITTED_BY_ACCESS
        assert decision.identity == ""
        assert decision.expires_at is None

    def test_an_identity_of_the_wrong_type_is_dropped_not_raised(self) -> None:
        @dataclass(frozen=True)
        class Odd(g.AssertionResult):
            email: object = None
            expires_at: object = "soon"

        decision = access_guard(lambda tok: Odd(valid=True, email=42)).check(
            "GET", "/api/events", public()
        )
        assert decision.allowed is True
        assert decision.identity == ""
        assert decision.expires_at is None

    def test_the_identity_never_reaches_repr_or_to_dict(self) -> None:
        decision = access_guard().check("GET", "/api/events", public())
        assert OPERATOR not in repr(decision)
        assert OPERATOR not in str(decision.to_dict())
        assert set(decision.to_dict()) == {"allowed", "guarded", "status", "code", "reason"}

    def test_a_refusal_carries_no_identity(self) -> None:
        guard = access_guard(access_verifier(emails=frozenset({"someone@example.net"})))
        decision = guard.check("GET", "/api/events", public())
        assert decision.allowed is False
        assert decision.admitted_by == ""
        assert decision.identity == ""
        assert decision.expires_at is None


class TestTheAssertionNeedsTheBrowserToVouchForIt:
    """Criterion 4, first half: the CSRF rule extends to the assertion path."""

    def test_no_origin_and_no_metadata_is_refused(self) -> None:
        decision = access_guard().check("POST", "/api/mic/mute", public(**{"Sec-Fetch-Site": None}))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_WITHOUT_ORIGIN_CODE
        assert decision.status == 403

    @pytest.mark.parametrize(
        "site", ["cross-site", "same-site", "none", "SAME-ORIGIN", "same-origin-ish"]
    )
    def test_every_other_sec_fetch_site_is_refused(self, site: str) -> None:
        decision = access_guard().check("GET", "/api/events", public(**{"Sec-Fetch-Site": site}))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_WITHOUT_ORIGIN_CODE

    def test_the_correct_bearer_secret_vouches_so_it_is_not_the_jwt_alone(self) -> None:
        """Spec c47 is about a request admitted by the JWT *alone*. A bearer header
        cannot be attached by a cross-site page (rule 5), so with it a non-browser
        client needs no Origin — but still needs the assertion."""
        guard = access_guard()
        decision = guard.check(
            "POST",
            "/api/mic/mute",
            public(Authorization=f"Bearer {MARKER_SECRET}", **{"Sec-Fetch-Site": None}),
        )
        assert decision.allowed is True, decision.code
        assert decision.admitted_by == g.ADMITTED_BY_ACCESS
        assert decision.identity == OPERATOR

    @pytest.mark.parametrize(
        "credential",
        [
            {"Authorization": "Bearer not-the-secret"},
            {"Authorization": f"Basic {MARKER_SECRET}"},
            # the cookie is as ambient as the assertion itself, so it vouches for nothing
            {"Cookie": f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}"},
        ],
    )
    def test_nothing_else_vouches_for_an_assertion(self, credential: dict[str, str]) -> None:
        decision = access_guard().check(
            "POST", "/api/mic/mute", public(**{"Sec-Fetch-Site": None}, **credential)
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_WITHOUT_ORIGIN_CODE

    def test_a_foreign_origin_is_refused_by_the_origin_rule_first(self) -> None:
        decision = access_guard().check(
            "POST", "/api/mic/mute", public(Origin="https://evil.example")
        )
        assert decision.code == g.REFUSED_ORIGIN_CODE

    def test_a_cross_site_request_never_reaches_the_verifier(self) -> None:
        """No JWKS fetch on a request the browser did not vouch for."""
        calls: list[str] = []

        def spy(tok: str) -> g.AssertionResult:
            calls.append(tok)
            return g.AssertionResult(valid=True)

        access_guard(spy).check("GET", "/api/events", public(**{"Sec-Fetch-Site": "cross-site"}))
        assert calls == []

    def test_a_missing_assertion_is_reported_before_the_csrf_rule(self) -> None:
        decision = access_guard().check(
            "GET",
            "/api/events",
            public(**{"Cf-Access-Jwt-Assertion": None, "Sec-Fetch-Site": None}),
        )
        assert decision.code == g.REFUSED_ACCESS_MISSING_CODE
        assert decision.status == 401

    def test_the_refusal_names_nothing_the_client_sent(self) -> None:
        tok = token()
        decision = access_guard().check(
            "GET", "/api/events", public(**{"Sec-Fetch-Site": "cross-site"})
        )
        assert tok not in decision.reason
        assert "cross-site" not in decision.reason


class TestAnUnavailableJwksIsA503:
    """Criterion 4, second half, and C3: the outage is recorded."""

    @staticmethod
    def down() -> object:
        raise OSError("synthetic: the JWKS host is unreachable")

    def test_an_unreachable_jwks_answers_503_with_its_own_code(self) -> None:
        decision = access_guard(access_verifier(fetch=self.down)).check(
            "GET", "/api/events", public()
        )
        assert decision.allowed is False
        assert decision.status == 503
        assert decision.code == g.ACCESS_UNAVAILABLE_CODE == a.UNAVAILABLE_CODE
        assert decision.reason == a.REASONS[a.UNAVAILABLE_CODE]

    def test_a_plain_result_with_the_unavailable_code_is_also_a_503(self) -> None:
        guard = access_guard(lambda tok: g.AssertionResult(code=g.ACCESS_UNAVAILABLE_CODE))
        assert guard.check("GET", "/api/events", public()).status == 503

    def test_the_outage_is_recorded_once_per_transition_and_counted_per_request(self) -> None:
        recorded: list[tuple[str, str]] = []
        state = {"up": False}

        def flaky(tok: str) -> g.AssertionResult:
            if state["up"]:
                return g.AssertionResult(valid=True)
            return g.AssertionResult(code=g.ACCESS_UNAVAILABLE_CODE)

        guard = access_guard(flaky, on_degrade=lambda c, r: recorded.append((c, r)))
        for _ in range(3):
            assert guard.check("GET", "/api/events", public()).status == 503
        assert [c for c, _ in recorded] == [g.ACCESS_UNAVAILABLE_CODE]
        assert guard.access_unavailable == 3
        state["up"] = True
        assert guard.check("GET", "/api/events", public()).allowed is True
        state["up"] = False
        assert guard.check("GET", "/api/events", public()).status == 503
        assert [c for c, _ in recorded] == [g.ACCESS_UNAVAILABLE_CODE] * 2
        assert all(token() not in r for _, r in recorded)

    def test_a_broken_degradation_sink_does_not_turn_503_into_a_crash(self) -> None:
        def sink(code: str, reason: str) -> None:
            raise RuntimeError("sink down")

        guard = access_guard(access_verifier(fetch=self.down), on_degrade=sink)
        assert guard.check("GET", "/api/events", public()).status == 503
        assert guard.hook_errors == 1


class TestAccessRefusalsKeepTheirCodes:
    def test_a_forged_signature_is_401_with_accesss_code_and_reason(self) -> None:
        forged = token(pair=keypair("kid-1", seed=99))
        decision = access_guard().check(
            "GET", "/api/events", public(**{"Cf-Access-Jwt-Assertion": forged})
        )
        assert decision.status == 401
        assert decision.code == a.BAD_SIGNATURE_CODE
        assert decision.reason == a.REASONS[a.BAD_SIGNATURE_CODE]

    def test_an_expired_assertion_is_401(self) -> None:
        stale = token(claims(exp=NOW - 1))
        decision = access_guard().check(
            "GET", "/api/events", public(**{"Cf-Access-Jwt-Assertion": stale})
        )
        assert decision.status == 401
        assert decision.code == a.EXPIRED_CODE

    def test_another_person_is_403(self) -> None:
        guard = access_guard(access_verifier(emails=frozenset({"someone@example.net"})))
        decision = guard.check("GET", "/api/events", public())
        assert decision.status == 403
        assert decision.code == a.EMAIL_NOT_ALLOWED_CODE

    def test_a_service_token_is_403(self) -> None:
        service = token(claims(common_name="synthetic.access", email=None))
        decision = access_guard().check(
            "GET", "/api/events", public(**{"Cf-Access-Jwt-Assertion": service})
        )
        assert decision.status == 403
        assert decision.code == a.SERVICE_TOKEN_CODE

    def test_a_partial_configuration_refuses_every_assertion(self) -> None:
        recorded: list[str] = []
        verifier = a.verifier_from_env(
            {a.ENV_TEAM_DOMAIN: TEAM}, on_degrade=lambda c, r: recorded.append(c)
        )
        decision = access_guard(verifier).check("GET", "/api/events", public())
        assert decision.allowed is False
        assert decision.status == 401
        assert decision.code == a.CONFIG_INCOMPLETE_CODE
        assert recorded == [a.CONFIG_INCOMPLETE_CODE]

    def test_a_verifier_reason_is_never_echoed(self) -> None:
        tok = token()
        guard = access_guard(
            lambda t: g.AssertionResult(code="http-access-custom", reason=f"saw {t}")
        )
        decision = guard.check("GET", "/api/events", public(**{"Cf-Access-Jwt-Assertion": tok}))
        assert decision.allowed is False
        assert tok not in decision.reason
        assert decision.reason == "the Access assertion was refused"

    def test_the_status_mapping_pins_accesss_literals(self) -> None:
        assert g.ACCESS_UNAVAILABLE_CODE == a.UNAVAILABLE_CODE
        assert g._ACCESS_FORBIDDEN_CODES == {a.SERVICE_TOKEN_CODE, a.EMAIL_NOT_ALLOWED_CODE}
